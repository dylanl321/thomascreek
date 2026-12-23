import ARKit
import Foundation
import RoomPlan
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
}

/// Drives one RoomPlan session: the standard coaching UI, automatic photos, optional
/// "Next room" (same AR session, so rooms line up for StructureBuilder), area markers, and RoomBuilder.
@MainActor
final class ScanController: NSObject, ObservableObject, @preconcurrency RoomCaptureViewDelegate, RoomCaptureSessionDelegate {
    enum Phase: Equatable {
        case scanning
        case processing
        /// The last room is built; waiting for the person to walk to the next one and tap Start.
        case waitingForNextRoom
        case failed(String)
    }

    @Published var phase: Phase = .scanning
    @Published var roomCount = 0
    @Published var photoCount = 0
    @Published var areaCount = 0
    /// Door and stairs markers set so far.
    @Published var markCount = 0
    /// Floor the phone is on now (0 where the scan started), from its height.
    @Published var level = 0
    /// Shown briefly after a room RoomPlan couldn't build was skipped.
    @Published var notice: String?
    /// Shown until tapped: something the person must not miss (a lost room, a paused scan).
    @Published var alertNotice: String?
    /// Names of rooms RoomPlan couldn't build, reported once the scan is saved.
    @Published private(set) var skippedRooms: [String] = []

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
    let mode: ScanMode
    private var continueAfterProcessing = false
    /// After processing, start the next pass straight away (walkthrough, stairs) or wait for Start.
    private var startNextRightAway = false
    /// Names of the rooms built so far, for the progress chip and list on the scan screen.
    @Published var finishedRooms: [String] = []
    private var cancelled = false
    private var started = false
    private var worldMap: ARWorldMap?

    init(description: String, mode: ScanMode = .rooms) {
        descriptions = [description]
        self.mode = mode
        super.init()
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

    /// Next room in the rooms flow: finish this one, then wait until the person is in the next room.
    func nextRoom(description: String) {
        nextRoom(description: description, level: level, rightAway: false)
    }

    /// Name of the room being scanned now (for the chip), or nil when it has none yet.
    var currentRoomName: String? {
        guard rooms.count < descriptions.count else { return nil }
        let text = descriptions[rooms.count].trimmingCharacters(in: .whitespacesAndNewlines)
        return text.isEmpty ? nil : RoomLibrary.roomName(from: text)
    }

    /// Tapped Start after walking to the next room.
    func startNextRoom() {
        guard phase == .waitingForNextRoom else { return }
        beginPass()
    }

    private func beginPass() {
        photos.beginRoom(rooms.count)
        captureView.captureSession.run(configuration: RoomCaptureSession.Configuration())
        passStarted = Date()
        longPassNoticed = false
        phase = .scanning
    }

    private func nextRoom(description: String, level newLevel: Int, rightAway: Bool) {
        guard phase == .scanning else { return }
        startNextRightAway = rightAway
        descriptions.append(description)
        levels.append(newLevel)
        liveRoom = nil
        continueAfterProcessing = true
        phase = .processing
        // No photos while walking to the next room: they would count against the room just finished.
        photos.pause()
        captureView.captureSession.stop(pauseARSession: false)
    }

    func finish() {
        if phase == .waitingForNextRoom {
            // Done while between rooms: the rooms so far are built, nothing more to capture.
            levelTimer?.invalidate()
            photos.stop()
            voice.stop()
            descriptions = Array(descriptions.prefix(rooms.count))
            levels = Array(levels.prefix(rooms.count))
            phase = .processing
            arSession.getCurrentWorldMap { [weak self] map, _ in
                DispatchQueue.main.async {
                    self?.worldMap = map
                    self?.arSession.pause()
                    self?.complete()
                }
            }
            return
        }
        guard phase == .scanning else { return }
        levelTimer?.invalidate()
        continueAfterProcessing = false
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

    /// Mark the spot the phone is standing in as a named area of the room being scanned.
    func markArea(name: String, exclude: Bool) {
        guard phase == .scanning else { return }
        // A spot marked while tracking is lost can land metres away; ask again instead.
        guard let frame = arSession.currentFrame, case .normal = frame.camera.trackingState else {
            notice = "Hold still a moment, then mark again."
            UINotificationFeedbackGenerator().notificationOccurred(.warning)
            return
        }
        let p = frame.camera.transform.columns.3
        let trimmed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        let label = trimmed.isEmpty ? (exclude ? "Not this room" : "Area \(areas.count + 1)") : trimmed
        areas.append(AreaMarker(name: label, position: [p.x, p.y, p.z], roomIndex: rooms.count, exclude: exclude,
                                timestamp: frame.timestamp))
        areaCount = areas.count
        notice = exclude ? "Marked here as not this room." : "Marked \(label)."
        UINotificationFeedbackGenerator().notificationOccurred(.success)
    }

    /// True once there is something a Cancel would throw away.
    var hasProgress: Bool { photoCount > 0 || !rooms.isEmpty || !areas.isEmpty }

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
            notice = "Hold still a moment, then mark again."
            return
        }
        let p = frame.camera.transform.columns.3
        let name = leadsTo.trimmingCharacters(in: .whitespacesAndNewlines)
        doorMarks.append(DoorLink(roomIndex: rooms.count, doorId: nil,
                                  leadsTo: name.isEmpty ? (outside ? "Outside" : "Another room") : name,
                                  leadsToRoomIndex: nil, outside: outside, position: [p.x, p.y, p.z],
                                  source: .marked, timestamp: frame.timestamp))
        markCount = doorMarks.count + stairMarks.count
        notice = "Door marked: leads to \(doorMarks.last?.leadsTo ?? "")."
    }

    /// Standing on the bottom or top step.
    func markStairs(_ end: StairMark.End) {
        guard phase == .scanning, let frame = arSession.currentFrame else { return }
        guard case .normal = frame.camera.trackingState else {
            notice = "Hold still a moment, then mark again."
            return
        }
        let p = frame.camera.transform.columns.3
        stairMarks.append(StairMark(position: [p.x, p.y, p.z], roomIndex: rooms.count, end: end,
                                    timestamp: frame.timestamp, source: "marked"))
        markCount = doorMarks.count + stairMarks.count
        notice = end == .bottom ? "Bottom of the stairs marked." : "Top of the stairs marked."
    }

    /// Walkthrough: start the next room without asking anything. It's named later from a marker,
    /// a voice note, the Doors list or what's in it.
    func newRoomQuietly() {
        nextRoom(description: "", level: level, rightAway: true)
        notice = "Room \(rooms.count + 2) started. Keep walking."
    }

    private func watchLevel() {
        guard let frame = arSession.currentFrame else { return }
        guard case .normal = frame.camera.trackingState else { return }
        if phase == .scanning, !longPassNoticed, Date().timeIntervalSince(passStarted) > 4 * 60 {
            // RoomPlan is happiest with passes under about five minutes.
            longPassNoticed = true
            notice = mode == .walkthrough ? "Long scan: tap New room as you step into the next room."
                                          : "Long scan: tap Next room as you step into the next room."
        }
        let p = frame.camera.transform.columns.3
        guard let climb = levelWatcher.update(position: SIMD3<Float>(p.x, p.y, p.z), time: frame.timestamp) else { return }
        level = climb.level
        // The climb started in the pass being scanned and ends in the next one. Between rooms (waiting
        // for Start) both ends belong to the room about to start.
        let from = rooms.count
        let to = phase == .waitingForNextRoom ? from : from + 1
        stairMarks.append(StairMark(position: [climb.start.x, climb.start.y, climb.start.z], roomIndex: from,
                                    end: climb.up ? .bottom : .top, timestamp: climb.startTime, source: "auto"))
        stairMarks.append(StairMark(position: [climb.end.x, climb.end.y, climb.end.z], roomIndex: to,
                                    end: climb.up ? .top : .bottom, timestamp: climb.endTime, source: "auto"))
        markCount = doorMarks.count + stairMarks.count
        guard phase == .scanning else {
            // Still processing the last room: the next pass will be on the new floor anyway.
            if levels.count > rooms.count { levels[levels.count - 1] = climb.level }
            return
        }
        // RoomPlan builds one floor per pass, so a new floor starts a new room on its own.
        let floorName = LevelWatcher.levelName(climb.level)
        let way = climb.up ? "up the stairs" : "down the stairs"
        // They're already on the new floor, so capture starts again straight away.
        nextRoom(description: mode == .walkthrough ? "" : "\(floorName), \(way)", level: climb.level, rightAway: true)
        notice = "Went \(climb.up ? "up" : "down") a floor: started a new room (\(floorName.lowercased()))."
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
                                     ? Self.quietName(index: index, areas: areas, levels: levels)
                                     : RoomLibrary.roomName(from: text))
                UINotificationFeedbackGenerator().notificationOccurred(.success)
            } catch {
                guard !cancelled else { return }
                let name = index < descriptions.count ? RoomLibrary.roomName(from: descriptions[index]) : "Room \(index + 1)"
                skippedRooms.append(name)
                // Drop everything that belonged to the room that failed: its description (not the
                // next room's), its photos and its area markers, so later rooms keep their own labels.
                if index < descriptions.count { descriptions.remove(at: index) }
                if index < levels.count { levels.remove(at: index) }
                doorMarks.removeAll { $0.roomIndex == index }
                doorMarks = doorMarks.map { var d = $0; if d.roomIndex > index { d.roomIndex -= 1 }; return d }
                // Stairs marks of a failed pass are kept on the pass before it: they still show where stairs are.
                stairMarks = stairMarks.map { var m = $0; if m.roomIndex >= index { m.roomIndex = max(0, m.roomIndex - 1) }; return m }
                markCount = doorMarks.count + stairMarks.count
                photos.discardRoom(index)
                areas.removeAll { $0.roomIndex == index }
                areas = areas.map { var a = $0; if a.roomIndex > index { a.roomIndex -= 1 }; return a }
                areaCount = areas.count
                voice.dropRoom(index)
                if rooms.isEmpty && !continueAfterProcessing {
                    voice.stop()
                    UINotificationFeedbackGenerator().notificationOccurred(.error)
                    phase = .failed(Self.friendly(error))
                    return
                }
                alertNotice = "RoomPlan couldn't build \(name), so it was left out. "
                    + (continueAfterProcessing ? "Keep scanning the next room, or scan \(name) again later." : "The other rooms are saved.")
            }
            if continueAfterProcessing {
                continueAfterProcessing = false
                liveRoom = nil
                if startNextRightAway {
                    beginPass()
                } else {
                    phase = .waitingForNextRoom
                }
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
            names[i] = Self.quietName(index: i, areas: kept, levels: levels)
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
        output.mode = mode
        output.doorLinks = links
        output.stairs = stairMarks.filter { $0.roomIndex < count }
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
