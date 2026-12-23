import ARKit
import AVFoundation
import Foundation
import RoomPlan
import Speech
import simd

/// What the phone was pointing at when a voice note started: the door, window, opening, wall,
/// floor or object hit by the line straight out of the camera. `id` is the live RoomPlan
/// identifier; the final room from RoomBuilder can renumber things, so `center` and `dimensions`
/// let the Mac tools find the same element by kind and position.
struct VoiceTarget: Codable, Hashable {
    /// door, window, opening, wall, floor, object, or none (nothing in front of the camera yet).
    var kind: String
    var id: String?
    /// Object category from RoomPlan (table, sofa, stairs, ...), or the surface kind.
    var category: String?
    /// World-space center of the element (meters).
    var center: [Float]?
    var dimensions: [Float]?
    /// Where the camera line met it (world space, meters).
    var point: [Float]?
    var distance: Float?

    static let none = VoiceTarget(kind: "none")

    var label: String {
        switch kind {
        case "none": return "nothing yet"
        case "object": return (category ?? "object").capitalizedFirst
        default: return kind.capitalizedFirst
        }
    }
}

/// One thing said during a scan, split at a pause: "this door leads to the basement stairs".
struct VoiceNote: Codable, Hashable, Identifiable {
    var id: String
    /// Which room of the session ("Next room" count) it was said in.
    var roomIndex: Int
    var text: String
    /// ARFrame timestamps (seconds of system uptime) of the first word and the end of the note.
    var start: Double
    var end: Double
    /// Package-relative audio clip (voice/n1.m4a), kept so the words can be heard again or re-transcribed.
    var audioFile: String?
    /// Camera-to-world 4x4, column-major, at the first word.
    var camera: [Float]
    /// Camera position and unit viewing direction (ARKit -Z), both read from `camera`, so readers needn't invert it.
    var position: [Float]
    var forward: [Float]
    var target: VoiceTarget
    var locale: String
    /// true when the recognizer ran on the phone (no network).
    var onDevice: Bool
}

struct VoiceNotesFile: Codable {
    var convention: String
    var notes: [VoiceNote]

    static let conventionText = "One entry per spoken note, split at a pause. camera is camera-to-world (column-major 4x4, "
        + "meters, ARKit: looks down -Z, +Y up) at the first word; target is what the line straight out of the camera hit "
        + "then (live RoomPlan id plus world center/dimensions for matching against capturedroom.json); start/end are "
        + "ARFrame timestamps; text is the phone's transcript of audioFile."
}

private extension String {
    var capitalizedFirst: String { prefix(1).uppercased() + dropFirst() }
}

// MARK: - What is the phone pointing at?

enum TargetFinder {
    /// Doors, windows and openings sit in their wall's plane; one this much farther than the wall still wins.
    static let insetTolerance: Float = 0.3
    static let maxDistance: Float = 12

    static func find(room: CapturedRoom?, camera: simd_float4x4) -> VoiceTarget {
        guard let room else { return .none }
        let origin = SIMD3<Float>(camera.columns.3.x, camera.columns.3.y, camera.columns.3.z)
        let forward = -simd_normalize(SIMD3<Float>(camera.columns.2.x, camera.columns.2.y, camera.columns.2.z))

        struct Hit { var t: Float; var target: VoiceTarget }
        var hits: [Hit] = []

        func surfaceKind(_ s: CapturedRoom.Surface) -> String {
            switch s.category {
            case .door: return "door"
            case .window: return "window"
            case .opening: return "opening"
            case .wall: return "wall"
            case .floor: return "floor"
            @unknown default: return "surface"
            }
        }

        func target(kind: String, id: UUID, category: String, transform: simd_float4x4, dims: simd_float3, t: Float) -> VoiceTarget {
            let c = transform.columns.3
            let p = origin + forward * t
            return VoiceTarget(kind: kind, id: id.uuidString, category: category, center: [c.x, c.y, c.z],
                               dimensions: [dims.x, dims.y, dims.z], point: [p.x, p.y, p.z], distance: t)
        }

        let surfaces = room.walls + room.doors + room.windows + room.openings + room.floors
        for s in surfaces {
            let kind = surfaceKind(s)
            // Doors and windows are thin targets: be generous so a rough point still counts.
            let margin: Float = (kind == "door" || kind == "window" || kind == "opening") ? 0.2 : 0
            if let t = hitRect(transform: s.transform, dims: s.dimensions, margin: margin, origin: origin, dir: forward) {
                hits.append(Hit(t: t, target: target(kind: kind, id: s.identifier, category: kind,
                                                      transform: s.transform, dims: s.dimensions, t: t)))
            }
        }
        for o in room.objects {
            if let t = hitBox(transform: o.transform, dims: o.dimensions, origin: origin, dir: forward) {
                hits.append(Hit(t: t, target: target(kind: "object", id: o.identifier, category: String(describing: o.category),
                                                      transform: o.transform, dims: o.dimensions, t: t)))
            }
        }

        let isInset: (String) -> Bool = { $0 == "door" || $0 == "window" || $0 == "opening" }
        if let nearest = hits.min(by: { $0.t < $1.t }) {
            if !isInset(nearest.target.kind) && nearest.target.kind != "object",
               let inset = hits.filter({ isInset($0.target.kind) && $0.t <= nearest.t + insetTolerance }).min(by: { $0.t < $1.t }) {
                return inset.target
            }
            return nearest.target
        }

        // Nothing straight ahead (looking through an open doorway RoomPlan hasn't closed yet):
        // take the door or opening closest to the line within about 20 degrees.
        var best: (Float, VoiceTarget)?
        for s in room.doors + room.openings {
            let c = SIMD3<Float>(s.transform.columns.3.x, s.transform.columns.3.y, s.transform.columns.3.z)
            let to = c - origin
            let d = simd_length(to)
            guard d > 0.1, d < maxDistance else { continue }
            let cosA = simd_dot(to / d, forward)
            guard cosA > cos(Float.pi / 9) else { continue }
            if best == nil || cosA > best!.0 {
                best = (cosA, target(kind: surfaceKind(s), id: s.identifier, category: surfaceKind(s),
                                     transform: s.transform, dims: s.dimensions, t: d))
            }
        }
        return best?.1 ?? .none
    }

    /// RoomPlan surfaces are rectangles in their local XY plane, centered on the transform.
    static func hitRect(transform: simd_float4x4, dims: simd_float3, margin: Float,
                        origin: SIMD3<Float>, dir: SIMD3<Float>) -> Float? {
        let inv = transform.inverse
        let o = inv * SIMD4<Float>(origin, 1)
        let d = inv * SIMD4<Float>(dir, 0)
        guard abs(d.z) > 1e-4 else { return nil }
        let t = -o.z / d.z
        guard t > 0.05, t < maxDistance else { return nil }
        let x = o.x + d.x * t, y = o.y + d.y * t
        guard abs(x) <= dims.x / 2 + margin, abs(y) <= dims.y / 2 + margin else { return nil }
        return t
    }

    /// RoomPlan objects are boxes centered on the transform with full extents `dims`.
    static func hitBox(transform: simd_float4x4, dims: simd_float3, origin: SIMD3<Float>, dir: SIMD3<Float>) -> Float? {
        let inv = transform.inverse
        let o4 = inv * SIMD4<Float>(origin, 1)
        let d4 = inv * SIMD4<Float>(dir, 0)
        let o = SIMD3<Float>(o4.x, o4.y, o4.z), d = SIMD3<Float>(d4.x, d4.y, d4.z)
        let half = dims / 2
        var tMin: Float = -.infinity, tMax: Float = .infinity
        for i in 0..<3 {
            if abs(d[i]) < 1e-6 {
                if abs(o[i]) > half[i] { return nil }
            } else {
                var t1 = (-half[i] - o[i]) / d[i], t2 = (half[i] - o[i]) / d[i]
                if t1 > t2 { swap(&t1, &t2) }
                tMin = max(tMin, t1); tMax = min(tMax, t2)
                if tMin > tMax { return nil }
            }
        }
        let t = tMin > 0.05 ? tMin : tMax
        return (t > 0.05 && t < maxDistance) ? t : nil
    }
}

// MARK: - Listening

/// Where the phone is and what it points at, sampled a few times a second while listening.
struct PoseSample {
    var time: Double
    var camera: simd_float4x4
    var roomIndex: Int
    var target: VoiceTarget
}

/// Optional hands-free notes during a scan. While on, it listens continuously; each stretch of
/// speech ended by a short pause becomes one `VoiceNote`, pinned to what the phone pointed at when
/// the first word was said. Recognition runs on the phone when it can, so it works without Wi-Fi.
/// Used from the main thread only (like ScanController); recognizer and audio callbacks hop back to it.
final class VoiceRecorder: ObservableObject {
    enum State: Equatable {
        case off
        case starting
        case listening
        case unavailable(String)
    }

    @Published private(set) var state: State = .off
    /// Words heard so far in the note being spoken.
    @Published private(set) var partial = ""
    /// What the phone points at right now (shown while listening).
    @Published private(set) var pointingAt: VoiceTarget = .none
    @Published private(set) var notes: [VoiceNote] = []
    /// The note just saved, shown briefly as a confirmation.
    @Published var justSaved: VoiceNote?

    /// Supplies the current camera, timestamp, room index and target; nil when tracking has no frame.
    var sample: (() -> PoseSample?)?

    let directory: URL
    static let pauseToSplit: Double = 1.3
    static let longestNote: Double = 45

    private let engine = AVAudioEngine()
    private var recognizer: SFSpeechRecognizer?
    private var poses: [PoseSample] = []
    private var timer: Timer?
    private var segment: Segment?
    private let tapLock = NSLock()
    /// Read by the audio thread under `tapLock`.
    private var tapSegment: Segment?
    private var clipCount = 0
    private var noteCount = 0

    /// One stretch of listening that ends at a pause: its own recognition request and audio clip.
    private final class Segment {
        let request = SFSpeechAudioBufferRecognitionRequest()
        var task: SFSpeechRecognitionTask?
        var file: AVAudioFile?
        let fileURL: URL
        let startedAt: Double
        var text = ""
        var firstWordAt: Double?
        var lastChangeAt: Double
        var ending = false
        var finished = false

        init(fileURL: URL, format: AVAudioFormat, now: Double) {
            self.fileURL = fileURL
            self.startedAt = now
            self.lastChangeAt = now
            let settings: [String: Any] = [AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: format.sampleRate,
                                           AVNumberOfChannelsKey: format.channelCount, AVEncoderBitRateKey: 48_000]
            file = try? AVAudioFile(forWriting: fileURL, settings: settings, commonFormat: format.commonFormat,
                                    interleaved: format.isInterleaved)
        }
    }

    init() {
        directory = FileManager.default.temporaryDirectory
            .appendingPathComponent("voice-\(UUID().uuidString)", isDirectory: true)
    }

    var isOn: Bool { state == .starting || state == .listening }

    func toggle() { isOn ? stop() : start() }

    func start() {
        guard !isOn else { return }
        state = .starting
        Self.askPermission { [weak self] allowed in
            DispatchQueue.main.async { self?.startListening(allowed: allowed) }
        }
    }

    private func startListening(allowed: Bool) {
        guard state == .starting else { return }
        guard allowed else {
            state = .unavailable("Allow the microphone and speech recognition for Room Scanner in Settings to use voice notes.")
            return
        }
        guard let recognizer = SFSpeechRecognizer(locale: Locale.current) ?? SFSpeechRecognizer(locale: Locale(identifier: "en-US")),
              recognizer.isAvailable else {
            state = .unavailable("Speech recognition isn't available right now.")
            return
        }
        self.recognizer = recognizer
        do {
            try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.record, mode: .measurement, options: [.duckOthers])
            try session.setActive(true)
            let input = engine.inputNode
            let format = input.outputFormat(forBus: 0)
            guard format.sampleRate > 0, format.channelCount > 0 else {
                teardownAudio()
                state = .unavailable("No microphone input.")
                return
            }
            input.removeTap(onBus: 0)
            input.installTap(onBus: 0, bufferSize: 2048, format: format) { [weak self] buffer, _ in
                self?.feed(buffer)
            }
            engine.prepare()
            try engine.start()
            beginSegment(format: format)
            timer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in self?.tick() }
            state = .listening
        } catch {
            teardownAudio()
            state = .unavailable("Couldn't start the microphone: \(error.localizedDescription)")
        }
    }

    /// Stop listening. Words already heard in the current note are kept.
    func stop() {
        guard isOn else { if case .unavailable = state { state = .off }; return }
        if let segment { closeSegment(segment, flush: true) }
        segment = nil
        setTapSegment(nil)
        teardownAudio()
        partial = ""
        state = .off
    }

    /// Everything recorded so far, finishing a note that is still being spoken.
    func collect() -> [VoiceNote] {
        stop()
        return notes
    }

    /// Drop the notes of a room RoomPlan couldn't build and renumber later rooms, like area markers.
    func dropRoom(_ index: Int) {
        notes.removeAll { note in
            guard note.roomIndex == index else { return false }
            if let f = note.audioFile { try? FileManager.default.removeItem(at: directory.appendingPathComponent((f as NSString).lastPathComponent)) }
            return true
        }
        notes = notes.map { var n = $0; if n.roomIndex > index { n.roomIndex -= 1 }; return n }
    }

    func discardAll() {
        stop()
        notes = []
        try? FileManager.default.removeItem(at: directory)
    }

    // MARK: internals

    private static func askPermission(_ done: @escaping (Bool) -> Void) {
        SFSpeechRecognizer.requestAuthorization { status in
            guard status == .authorized else { return done(false) }
            AVAudioApplication.requestRecordPermission { done($0) }
        }
    }

    private func setTapSegment(_ s: Segment?) {
        tapLock.lock(); tapSegment = s; tapLock.unlock()
    }

    private func feed(_ buffer: AVAudioPCMBuffer) {
        // Held while writing so a segment that was just closed never gets another buffer.
        tapLock.lock()
        defer { tapLock.unlock() }
        guard let s = tapSegment else { return }
        s.request.append(buffer)
        try? s.file?.write(from: buffer)
    }

    private func beginSegment(format: AVAudioFormat) {
        guard let recognizer else { return }
        clipCount += 1
        let url = directory.appendingPathComponent("clip_\(clipCount).m4a")
        let s = Segment(fileURL: url, format: format, now: CACurrentMediaTime())
        s.request.shouldReportPartialResults = true
        s.request.addsPunctuation = true
        s.request.taskHint = .dictation
        s.request.contextualStrings = ["doorway", "entryway", "basement stairs", "glass doors", "sliding door", "closet",
                                       "hallway", "mudroom", "pantry", "half bath", "French doors", "this leads to"]
        if recognizer.supportsOnDeviceRecognition { s.request.requiresOnDeviceRecognition = true }
        s.task = recognizer.recognitionTask(with: s.request) { [weak self] result, error in
            let text = result?.bestTranscription.formattedString
            let firstOffset = result?.bestTranscription.segments.first?.timestamp
            let isFinal = result?.isFinal ?? false
            DispatchQueue.main.async {
                self?.handle(segment: s, text: text, firstOffset: firstOffset, isFinal: isFinal || error != nil)
            }
        }
        segment = s
        setTapSegment(s)
    }

    private func handle(segment s: Segment, text: String?, firstOffset: TimeInterval?, isFinal: Bool) {
        guard !s.finished else { return }
        let now = CACurrentMediaTime()
        if let text, !text.isEmpty, text != s.text {
            if s.firstWordAt == nil {
                // Partial results arrive a little after the words; the pose a moment earlier is what was meant.
                s.firstWordAt = now - 0.7
            }
            if let firstOffset, firstOffset > 0 { s.firstWordAt = s.startedAt + firstOffset }
            s.text = text
            s.lastChangeAt = now
            if s === segment { partial = text }
        }
        if isFinal { finish(s) }
    }

    private func tick() {
        let now = CACurrentMediaTime()
        if let p = sample?() {
            poses.append(p)
            pointingAt = p.target
            poses.removeAll { $0.time < now - Self.longestNote - 5 }
        }
        guard let s = segment, state == .listening else { return }
        let spoken = !s.text.isEmpty
        if spoken && (now - s.lastChangeAt > Self.pauseToSplit || now - (s.firstWordAt ?? now) > Self.longestNote) {
            closeSegment(s, flush: false)
            startNextSegment()
        } else if !spoken && now - s.startedAt > 30 {
            // Long silence: start a fresh clip so files and requests stay small.
            closeSegment(s, flush: false)
            startNextSegment()
        }
    }

    private func startNextSegment() {
        let format = engine.inputNode.outputFormat(forBus: 0)
        beginSegment(format: format)
        partial = ""
    }

    /// Stop feeding a segment. The recognizer then sends its final words, which `finish` saves.
    /// With `flush`, the words heard so far are saved now (the scan is ending).
    private func closeSegment(_ s: Segment, flush: Bool) {
        guard !s.ending else { if flush { finish(s) }; return }
        s.ending = true
        if s === tapSegment { setTapSegment(nil) }
        s.request.endAudio()
        if flush { finish(s) }
        else {
            // Don't wait forever for a final result.
            DispatchQueue.main.asyncAfter(deadline: .now() + 3) { [weak self] in self?.finish(s) }
        }
    }

    private func finish(_ s: Segment) {
        guard !s.finished else { return }
        s.finished = true
        if !s.ending { s.ending = true; s.request.endAudio() }
        s.task?.finish()
        if s === tapSegment { setTapSegment(nil) }
        s.file?.close()
        s.file = nil
        let text = s.text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else {
            try? FileManager.default.removeItem(at: s.fileURL)
            return
        }
        let wordAt = s.firstWordAt ?? s.startedAt
        let pose = poses.min(by: { abs($0.time - wordAt) < abs($1.time - wordAt) }) ?? sample?()
        let camera = pose.map { m -> [Float] in
            let c = m.camera.columns
            return [c.0.x, c.0.y, c.0.z, c.0.w, c.1.x, c.1.y, c.1.z, c.1.w, c.2.x, c.2.y, c.2.z, c.2.w, c.3.x, c.3.y, c.3.z, c.3.w]
        } ?? []
        noteCount += 1
        let id = "n\(noteCount)"
        // Name the clip after the note (voice/n1.m4a), as the package contract expects.
        let clip = directory.appendingPathComponent("\(id).m4a")
        try? FileManager.default.removeItem(at: clip)
        let hasClip = (try? FileManager.default.moveItem(at: s.fileURL, to: clip)) != nil
        let position = camera.count == 16 ? [camera[12], camera[13], camera[14]] : []
        var forward: [Float] = []
        if camera.count == 16 {
            let f = -simd_normalize(SIMD3<Float>(camera[8], camera[9], camera[10]))
            forward = [f.x, f.y, f.z]
        }
        let note = VoiceNote(id: id, roomIndex: pose?.roomIndex ?? 0, text: text,
                             start: wordAt, end: s.lastChangeAt,
                             audioFile: hasClip ? "voice/\(id).m4a" : nil,
                             camera: camera, position: position, forward: forward, target: pose?.target ?? .none,
                             locale: recognizer?.locale.identifier ?? Locale.current.identifier,
                             onDevice: s.request.requiresOnDeviceRecognition)
        notes.append(note)
        justSaved = note
    }

    private func teardownAudio() {
        timer?.invalidate()
        timer = nil
        engine.inputNode.removeTap(onBus: 0)
        if engine.isRunning { engine.stop() }
        try? AVAudioSession.sharedInstance().setActive(false, options: [.notifyOthersOnDeactivation])
    }
}
