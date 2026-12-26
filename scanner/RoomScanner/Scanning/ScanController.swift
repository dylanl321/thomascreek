import ARKit
import Foundation
import RoomPlan
import simd
import UIKit

/// A spot marked during the scan: "this part is the dining nook", or "this is the hallway, not
/// this room". The Mac converter (scanner/tools) uses them to split a big shared space into areas
/// and to cut off floor and furniture that RoomPlan picked up through a doorway.
struct AreaMarker: Codable, Hashable {
    var name: String
    /// Camera position when the spot was marked (world space, meters). Only x and z are used.
    var position: [Float]
    /// Which room of the session ("Next room" count) the marker belongs to.
    var roomIndex: Int
    /// true: not part of this room (the hallway beyond a doorway, the next room of an open plan).
    var exclude: Bool
    var timestamp: Double
}

/// What a finished scan session hands to `PackageWriter`.
struct ScanOutput {
    var rooms: [CapturedRoom]
    var descriptions: [String]
    var photos: [CapturedPhoto]
    var photoDirectory: URL
    var worldMap: ARWorldMap?
    var areas: [AreaMarker]
    /// Spoken notes (VoiceNotes.swift) and the folder holding their audio clips.
    var voiceNotes: [VoiceNote] = []
    var voiceDirectory: URL?
    /// Names of rooms RoomPlan couldn't build; they were left out of the package.
    var skippedRooms: [String] = []
    var mode: ScanMode = .rooms
    /// Door markers, with `doorId` resolved to the nearest door of the built room where possible.
    var doorLinks: [DoorLink] = []
    var stairs: [StairMark] = []
    /// Floor of each room (pass), 0 where the scan started.
    var levels: [Int] = []
    /// The floor the scan started on: -1 basement, 0 main floor, 1 upstairs.
    var startFloor = 0
}

/// Drives one RoomPlan session: the standard coaching UI, automatic photos, "Next room" (same AR session, so
/// rooms line up for StructureBuilder) or a new part of an open space, door marks, and RoomBuilder.
@MainActor
final class ScanController: NSObject, ObservableObject, @preconcurrency RoomCaptureViewDelegate, RoomCaptureSessionDelegate {
    enum Phase: Equatable {
        case scanning
        /// Building the room just finished; the next one starts on its own.
        case processing
        case failed(String)
    }

    @Published var phase: Phase = .scanning
    @Published var roomCount = 0
    @Published var photoCount = 0
    /// Floor the phone is on now (0 where the scan started), from its height.
    @Published var level = 0
    /// The phone went up or down a floor: ask which room this is. The screen clears it.
    @Published var askRoomName = false
    /// The mark set last, while it can still be taken back from the notice.
    @Published private(set) var lastMark: LastMark?
    /// Shown briefly: what was just marked, or where the scan is now.
    @Published var notice: String?
    /// Shown until tapped: something the person must not miss (a lost room, a paused scan).
    @Published var alertNotice: String?
    /// Names of rooms RoomPlan couldn't build, reported once the scan is saved.
    @Published private(set) var skippedRooms: [String] = []

    enum LastMark: Equatable { case door, stairs }

    /// One named part of the pass being scanned. More than one when a part is open to the next, no wall between.
    private struct Part {
        var name: String
        /// Where the phone was while in this part, a few times a second.
        var trail: [SIMD3<Float>] = []
        var time: Double = 0

        /// A spot the person really stood in, nearest the middle of where they walked.
        var middle: SIMD3<Float>? {
            guard !trail.isEmpty else { return nil }
            let mean = trail.reduce(SIMD3<Float>.zero, +) / Float(trail.count)
            return trail.min { simd_distance($0, mean) < simd_distance($1, mean) }
        }
    }
    private var parts: [Part]
    private var partIndex = 0
    /// Name of the room (or the part of an open space) being scanned now, or nil when it has none yet.
    @Published private(set) var currentRoomName: String?
    /// The room being built while `phase` is `processing`.
    private(set) var finishing = "the room"
    /// Done was tapped: nothing more to walk.
    private(set) var finishingScan = false

    let arSession = ARSession()
    private(set) lazy var captureView: RoomCaptureView = {
        let view = RoomCaptureView(frame: .zero, arSession: arSession)
        view.delegate = self
        view.captureSession.delegate = self
        return view
    }()

    /// Optional spoken notes, pinned to what the phone points at.
    let voice = VoiceRecorder()
    /// RoomPlan's live model of the room being scanned, for working out what a voice note points at.
    private var liveRoom: CapturedRoom?

    var onComplete: ((ScanOutput) -> Void)?

    private let photos = PhotoCapturer()
    private var rooms: [CapturedRoom] = []
    /// One per room in the session, in order: the room being scanned is `descriptions[rooms.count]`.
    private var descriptions: [String]
    private var areas: [AreaMarker] = []
    private var doorMarks: [DoorLink] = []
    private var stairMarks: [StairMark] = []
    /// Floor of each pass, in order, like `descriptions`.
    private var levels: [Int] = [0]
    private var levelWatcher = LevelWatcher()
    private var levelTimer: Timer?
    private var passStarted = Date()
    private var longPassNoticed = false
    private var continueAfterProcessing = false
    /// How long the last pass ran: a room started by mistake and ended at once isn't reported as lost.
    private var lastPassLength: TimeInterval = 0
    /// Names of the rooms built so far, for the progress chip and list on the scan screen.
    @Published var finishedRooms: [String] = []
    private var cancelled = false
    private var started = false
    private var worldMap: ARWorldMap?

    /// The floor the scan started on: -1 basement, 0 main floor, 1 upstairs.
    let startFloor: Int
    /// The floor of the house the phone is on now.
    var floor: Int { startFloor + level }

    init(name: String, startFloor: Int) {
        self.startFloor = startFloor
        descriptions = [name]
        parts = [Part(name: name)]
        super.init()
        syncName()
        voice.sample = { [weak self] in self?.poseSample() }
    }

    nonisolated required init?(coder: NSCoder) { nil }
    nonisolated func encode(with coder: NSCoder) {}

    func start() {
        guard !started else { return }
        started = true
        captureView.captureSession.run(configuration: RoomCaptureSession.Configuration())
        photos.start(session: arSession) { [weak self] count in self?.photoCount = count }
        passStarted = Date()
        // Polls the camera like PhotoCapturer does, so RoomPlan keeps the AR session's delegate.
        levelTimer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.watchLevel() }
        }
    }

    private func syncName() {
        let text = parts[partIndex].name.trimmingCharacters(in: .whitespacesAndNewlines)
        currentRoomName = text.isEmpty ? nil : text
    }

    /// Every room and part named so far, the one being scanned included.
    var usedNames: [String] {
        finishedRooms + areas.filter { !$0.exclude }.map(\.name) + parts.map(\.name).filter { !$0.isEmpty }
    }

    /// Stepping into another room. `openPlan`: there is no wall between them, so it's scanned on as one space and
    /// the hub cuts it where each part was walked. Otherwise this room is built and the next starts on its own.
    func nextRoom(name: String, openPlan: Bool) {
        guard phase == .scanning else { return }
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        lastMark = nil
        if openPlan, !name.isEmpty {
            if let back = parts.firstIndex(where: { $0.name.caseInsensitiveCompare(name) == .orderedSame }) {
                partIndex = back   // walked back into a part they already named
            } else {
                parts.append(Part(name: name))
                partIndex = parts.count - 1
            }
            syncName()
            notice = "Now scanning \(name). Keep walking."
            return
        }
        startNextPass(name: name, level: level)
        notice = name.isEmpty ? "Walk into the next room." : "Walk into \(name)."
    }

    /// Fix or fill in the name of the room being scanned.
    func renameCurrent(_ name: String) {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, parts.indices.contains(partIndex) else { return }
        parts[partIndex].name = name
        if partIndex == 0 { descriptions[descriptions.count - 1] = name }
        syncName()
    }

    /// Fix the name of a room already finished in this scan.
    func renameFinished(_ index: Int, to name: String) {
        let name = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, finishedRooms.indices.contains(index), descriptions.indices.contains(index) else { return }
        let old = finishedRooms[index]
        for i in areas.indices where areas[i].roomIndex == index && areas[i].name == old { areas[i].name = name }
        finishedRooms[index] = name
        descriptions[index] = name
    }

    private func beginPass() {
        photos.beginRoom(rooms.count)
        captureView.captureSession.run(configuration: RoomCaptureSession.Configuration())
        passStarted = Date()
        longPassNoticed = false
        phase = .scanning
    }

    private func startNextPass(name: String, level newLevel: Int) {
        guard phase == .scanning else { return }
        finishing = currentRoomName ?? "the room"
        closeParts()
        descriptions.append(name)
        levels.append(newLevel)
        parts = [Part(name: name)]
        partIndex = 0
        syncName()
        liveRoom = nil
        continueAfterProcessing = true
        lastPassLength = Date().timeIntervalSince(passStarted)
        phase = .processing
        // No photos while walking to the next room: they would count against the room just finished.
        photos.pause()
        captureView.captureSession.stop(pauseARSession: false)
    }

    /// The pass is over: when it held several parts, mark each one where it was walked, for the hub to cut it there.
    private func closeParts() {
        guard parts.count > 1 else { return }
        for (i, part) in parts.enumerated() {
            guard let p = part.middle else { continue }
            let name = part.name.isEmpty ? "Room \(rooms.count + 1)" : part.name
            if i == 0 { descriptions[descriptions.count - 1] = name }
            areas.append(AreaMarker(name: name, position: [p.x, p.y, p.z], roomIndex: rooms.count, exclude: false,
                                    timestamp: part.time))
        }
    }

    func finish() {
        guard phase == .scanning else { return }
        levelTimer?.invalidate()
        finishing = currentRoomName ?? "the room"
        finishingScan = true
        closeParts()
        continueAfterProcessing = false
        lastPassLength = Date().timeIntervalSince(passStarted)
        phase = .processing
        photos.stop()
        voice.stop()
        // Save the world map before the session pauses, for relocalizing later scans.
        arSession.getCurrentWorldMap { [weak self] map, _ in
            DispatchQueue.main.async {
                guard let self else { return }
                self.worldMap = map
                self.captureView.captureSession.stop()
            }
        }
    }

    func cancel() {
        cancelled = true
        levelTimer?.invalidate()
        continueAfterProcessing = false
        photos.stop()
        photos.discardAll()
        voice.discardAll()
        captureView.captureSession.stop()
    }

    /// True once there is something a Cancel would throw away.
    var hasProgress: Bool { photoCount > 0 || !rooms.isEmpty }

    /// RoomPlan's own errors are terse ("The operation couldn't be completed"); add what to try.
    static func friendly(_ error: Error) -> String {
        let text = error.localizedDescription
        return "RoomPlan couldn't build the room (\(text)). Try again with the lights on, move slowly, "
            + "and point the phone at every wall and the floor."
    }

    /// Where the phone is and what it points at, for the voice note being spoken.
    private func poseSample() -> PoseSample? {
        guard let frame = arSession.currentFrame else { return nil }
        let camera = frame.camera.transform
        return PoseSample(time: frame.timestamp, camera: camera, roomIndex: rooms.count,
                          target: phase == .scanning ? TargetFinder.find(room: liveRoom, camera: camera) : .none)
    }

    // MARK: RoomCaptureSessionDelegate

    // RoomPlan calls this off the main thread; hop over before touching state.
    nonisolated func captureSession(_ session: RoomCaptureSession, didUpdate room: CapturedRoom) {
        Task { @MainActor [weak self] in self?.liveRoom = room }
    }

    /// Standing in a doorway: say where it goes. `leadsTo` is a room name (another room of this scan,
    /// or a place not scanned yet). The door itself is found once the room is built.
    func markDoor(leadsTo: String, outside: Bool) {
        guard phase == .scanning, let frame = arSession.currentFrame else { return }
        guard case .normal = frame.camera.trackingState else {
            lastMark = nil
            notice = "Hold still a moment, then mark again."
            return
        }
        let p = frame.camera.transform.columns.3
        let name = leadsTo.trimmingCharacters(in: .whitespacesAndNewlines)
        doorMarks.append(DoorLink(roomIndex: rooms.count, doorId: nil,
                                  leadsTo: name.isEmpty ? (outside ? "Outside" : "Another room") : name,
                                  leadsToRoomIndex: nil, outside: outside, position: [p.x, p.y, p.z],
                                  source: .marked, timestamp: frame.timestamp))
        lastMark = .door
        notice = "Marked: this door goes to \(doorMarks.last?.leadsTo ?? "")."
        UINotificationFeedbackGenerator().notificationOccurred(.success)
    }

    /// Standing on the bottom or top step.
    func markStairs(_ end: StairMark.End) {
        guard phase == .scanning, let frame = arSession.currentFrame else { return }
        guard case .normal = frame.camera.trackingState else {
            lastMark = nil
            notice = "Hold still a moment, then mark again."
            return
        }
        let p = frame.camera.transform.columns.3
        stairMarks.append(StairMark(position: [p.x, p.y, p.z], roomIndex: rooms.count, end: end,
                                    timestamp: frame.timestamp, source: "marked"))
        lastMark = .stairs
        notice = end == .bottom ? "Marked: stairs go up from here." : "Marked: stairs go down from here."
        UINotificationFeedbackGenerator().notificationOccurred(.success)
    }

    func clearNotice() {
        notice = nil
        lastMark = nil
    }

    /// Take back the door or stairs marked last (Undo in the notice).
    func undoLastMark() {
        switch lastMark {
        case .door: _ = doorMarks.popLast()
        case .stairs:
            if let i = stairMarks.lastIndex(where: { $0.source == "marked" }) { stairMarks.remove(at: i) }
        case nil: return
        }
        lastMark = nil
        notice = "Mark taken back."
    }

    private func watchLevel() {
        guard let frame = arSession.currentFrame else { return }
        guard case .normal = frame.camera.trackingState else { return }
        if phase == .scanning, !longPassNoticed, Date().timeIntervalSince(passStarted) > 4 * 60 {
            // RoomPlan is happiest with passes under about five minutes.
            longPassNoticed = true
            lastMark = nil
            notice = "Long scan. Tap Next room when you step into another room."
        }
        let p = frame.camera.transform.columns.3
        if phase == .scanning, parts.indices.contains(partIndex) {
            parts[partIndex].trail.append(SIMD3<Float>(p.x, p.y, p.z))
            parts[partIndex].time = frame.timestamp
        }
        guard let climb = levelWatcher.update(position: SIMD3<Float>(p.x, p.y, p.z), time: frame.timestamp) else { return }
        level = climb.level
        // The climb started in the pass being scanned and ends in the next one.
        let from = rooms.count
        let to = from + 1
        stairMarks.append(StairMark(position: [climb.start.x, climb.start.y, climb.start.z], roomIndex: from,
                                    end: climb.up ? .bottom : .top, timestamp: climb.startTime, source: "auto"))
        stairMarks.append(StairMark(position: [climb.end.x, climb.end.y, climb.end.z], roomIndex: to,
                                    end: climb.up ? .top : .bottom, timestamp: climb.endTime, source: "auto"))
        guard phase == .scanning else {
            // Still processing the last room: the next pass will be on the new floor anyway.
            if levels.count > rooms.count { levels[levels.count - 1] = climb.level }
            return
        }
        // RoomPlan builds one floor per pass, so a new floor starts a new room on its own.
        startNextPass(name: "", level: climb.level)
        lastMark = nil
        notice = "You went \(climb.up ? "up" : "down") a floor, so a new room started."
        askRoomName = true
    }

    // MARK: RoomCaptureViewDelegate

    func captureView(shouldPresent roomDataForProcessing: CapturedRoomData, error: Error?) -> Bool {
        guard !cancelled else { return false }
        Task { @MainActor in
            let index = rooms.count
            do {
                let builder = RoomBuilder(options: [.beautifyObjects])
                let room = try await builder.capturedRoom(from: roomDataForProcessing)
                // Cancel tapped while RoomPlan was building: drop the room, don't save or rescan.
                guard !cancelled else { return }
                rooms.append(room)
                roomCount = rooms.count
                let text = index < descriptions.count ? descriptions[index] : ""
                finishedRooms.append(text.trimmingCharacters(in: .whitespaces).isEmpty
                                     ? Self.quietName(index: index, areas: areas, levels: levels.map { $0 + startFloor })
                                     : RoomLibrary.roomName(from: text))
                UINotificationFeedbackGenerator().notificationOccurred(.success)
            } catch {
                guard !cancelled else { return }
                let given = index < descriptions.count ? descriptions[index].trimmingCharacters(in: .whitespaces) : ""
                let name = given.isEmpty ? "Room \(index + 1)" : RoomLibrary.roomName(from: given)
                // A few seconds is a room started by mistake (Next room, then Done), not one to report as lost.
                let meant = lastPassLength > 8 || (rooms.isEmpty && !continueAfterProcessing)
                if meant { skippedRooms.append(name) }
                // Drop everything that belonged to the room that failed: its description (not the
                // next room's), its photos and its area markers, so later rooms keep their own labels.
                if index < descriptions.count { descriptions.remove(at: index) }
                if index < levels.count { levels.remove(at: index) }
                doorMarks.removeAll { $0.roomIndex == index }
                doorMarks = doorMarks.map { var d = $0; if d.roomIndex > index { d.roomIndex -= 1 }; return d }
                // Stairs marks of a failed pass are kept on the pass before it: they still show where stairs are.
                stairMarks = stairMarks.map { var m = $0; if m.roomIndex >= index { m.roomIndex = max(0, m.roomIndex - 1) }; return m }
                photos.discardRoom(index)
                areas.removeAll { $0.roomIndex == index }
                areas = areas.map { var a = $0; if a.roomIndex > index { a.roomIndex -= 1 }; return a }
                voice.dropRoom(index)
                if rooms.isEmpty && !continueAfterProcessing {
                    voice.stop()
                    UINotificationFeedbackGenerator().notificationOccurred(.error)
                    phase = .failed(Self.friendly(error))
                    return
                }
                if meant {
                    alertNotice = "\(name) couldn't be built, so it was left out. "
                        + (continueAfterProcessing ? "Keep going, and scan it again later." : "The other rooms are saved.")
                }
            }
            if continueAfterProcessing {
                continueAfterProcessing = false
                liveRoom = nil
                beginPass()
            } else {
                complete()
            }
        }
        // We present our own dollhouse preview instead of RoomPlan's result view.
        return false
    }

    /// The app came back from the background: if the capture stopped meanwhile, say how to keep what's done.
    func returnedToForeground() {
        guard phase == .scanning, started else { return }
        if let frame = arSession.currentFrame, case .normal = frame.camera.trackingState { return }
        alertNotice = "The scan paused while the app was away. Point at the room to pick up again, or tap Done to keep the rooms so far."
    }

    private func complete() {
        levelTimer?.invalidate()
        photos.stop()
        let count = rooms.count
        let kept = areas.filter { $0.roomIndex < count }
        let doors = DoorFinder.doors(in: rooms)
        // Tie each Door marker to the door it was set beside.
        var links: [DoorLink] = []
        for var mark in doorMarks where mark.roomIndex < count {
            if let position = mark.position, let door = DoorFinder.nearest(to: position, roomIndex: mark.roomIndex, in: doors) {
                mark.doorId = door.id
            }
            links.append(mark)
        }
        // A door that names another pass of this scan joins the two.
        var names = Array(descriptions.prefix(count))
        for i in names.indices where names[i].trimmingCharacters(in: .whitespaces).isEmpty {
            names[i] = Self.quietName(index: i, areas: kept, levels: levels.map { $0 + startFloor })
        }
        let roomNames = names.map(RoomLibrary.roomName(from:))
        for i in links.indices {
            if let match = roomNames.firstIndex(where: { $0.caseInsensitiveCompare(links[i].leadsTo) == .orderedSame }),
               match != links[i].roomIndex {
                links[i].leadsToRoomIndex = match
            }
        }
        var output = ScanOutput(rooms: rooms, descriptions: names,
                                photos: photos.photos.filter { $0.record.roomIndex < count },
                                photoDirectory: photos.directory, worldMap: worldMap,
                                areas: kept,
                                voiceNotes: voice.collect().filter { $0.roomIndex < count },
                                voiceDirectory: voice.directory,
                                skippedRooms: skippedRooms)
        output.doorLinks = links
        output.stairs = stairMarks.filter { $0.roomIndex < count }
        output.startFloor = startFloor
        output.levels = (0..<count).map { $0 < levels.count ? levels[$0] : 0 }
        onComplete?(output)
    }

    /// A pass started without a name: the first area marked in it, else its floor and number.
    static func quietName(index: Int, areas: [AreaMarker], levels: [Int]) -> String {
        if let area = areas.first(where: { $0.roomIndex == index && !$0.exclude }) { return area.name }
        let level = index < levels.count ? levels[index] : 0
        return level == 0 ? "Room \(index + 1)" : "\(LevelWatcher.levelName(level)) room \(index + 1)"
    }
}
