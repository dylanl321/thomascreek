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
}

/// Drives one RoomPlan session: the standard coaching UI, automatic photos, optional
/// "Next room" (same AR session, so rooms line up for StructureBuilder), area markers, and RoomBuilder.
@MainActor
final class ScanController: NSObject, ObservableObject, @preconcurrency RoomCaptureViewDelegate, RoomCaptureSessionDelegate {
    enum Phase: Equatable {
        case scanning
        case processing
        case failed(String)
    }

    @Published var phase: Phase = .scanning
    @Published var roomCount = 0
    @Published var photoCount = 0
    @Published var areaCount = 0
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
    private var continueAfterProcessing = false
    private var cancelled = false
    private var started = false
    private var worldMap: ARWorldMap?

    init(description: String) {
        descriptions = [description]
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
    }

    /// Finish this room but keep the AR session running, then start scanning the next one.
    func nextRoom(description: String) {
        guard phase == .scanning else { return }
        descriptions.append(description)
        liveRoom = nil
        continueAfterProcessing = true
        phase = .processing
        // No photos while walking to the next room: they would count against the room just finished.
        photos.pause()
        captureView.captureSession.stop(pauseARSession: false)
    }

    func finish() {
        guard phase == .scanning else { return }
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
                UINotificationFeedbackGenerator().notificationOccurred(.success)
            } catch {
                guard !cancelled else { return }
                let name = index < descriptions.count ? RoomLibrary.roomName(from: descriptions[index]) : "Room \(index + 1)"
                skippedRooms.append(name)
                // Drop everything that belonged to the room that failed: its description (not the
                // next room's), its photos and its area markers, so later rooms keep their own labels.
                if index < descriptions.count { descriptions.remove(at: index) }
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
                photos.beginRoom(rooms.count)
                captureView.captureSession.run(configuration: RoomCaptureSession.Configuration())
                phase = .scanning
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
        photos.stop()
        let output = ScanOutput(rooms: rooms, descriptions: Array(descriptions.prefix(rooms.count)),
                                photos: photos.photos.filter { $0.record.roomIndex < rooms.count },
                                photoDirectory: photos.directory, worldMap: worldMap,
                                areas: areas.filter { $0.roomIndex < rooms.count },
                                voiceNotes: voice.collect().filter { $0.roomIndex < rooms.count },
                                voiceDirectory: voice.directory,
                                skippedRooms: skippedRooms)
        onComplete?(output)
    }
}
