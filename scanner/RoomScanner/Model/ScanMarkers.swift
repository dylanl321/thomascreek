import Foundation
import RoomPlan
import simd

/// How a scan session was run. Stored as `manifest.scanMode`.
enum ScanMode: String, Codable, Hashable {
    /// One room per pass, each named with "Next room" (the original flow).
    case rooms
    /// One walk through several rooms. Passes start with "New room" (no questions), on their own when
    /// the phone goes up or down a floor, and the hub splits each pass into rooms by its walls and doors.
    case walkthrough
}

/// Which room a door or opening leads to. One file per package, `doorlinks.json`, because the hub
/// (PUT /v1/scans/{id}/doors) and voice notes write links too. See scanner/docs/upload-contract.md.
struct DoorLink: Codable, Hashable {
    enum Source: String, Codable, Hashable {
        /// Picked in the Doors list after the scan.
        case user
        /// A Door marker set while standing in the doorway.
        case marked
        /// Said out loud during the scan (voice notes).
        case voice
    }

    var roomIndex: Int
    /// RoomPlan identifier of the door or opening; nil when no door was near the marker.
    var doorId: String?
    /// Free name: another scanned room ("Kitchen") or a place not scanned yet ("Basement stairs").
    var leadsTo: String
    /// Set when the door leads to another room of this same scan.
    var leadsToRoomIndex: Int?
    var outside: Bool
    /// Where the phone stood when the door was marked (world space, metres).
    var position: [Float]?
    var source: Source
    /// AR frame time of a Door marker. Lets readers tell which side the walker came from.
    var timestamp: Double?
}

struct DoorLinksFile: Codable {
    var links: [DoorLink]
}

/// One end of a flight of stairs, marked by hand or found by the level watcher.
struct StairMark: Codable, Hashable {
    enum End: String, Codable, Hashable { case bottom, top }

    var position: [Float]
    var roomIndex: Int
    var end: End
    var timestamp: Double
    /// "marked" (Mark › Stairs) or "auto" (the phone went up or down a floor). Optional for readers.
    var source: String?
}

/// A door or opening of a saved scan, as listed in the Doors screen.
struct ScanDoor: Identifiable, Hashable {
    var id: String            // RoomPlan identifier
    var roomIndex: Int
    var kind: String          // "door" or "opening"
    var isOpen: Bool?
    var width: Float
    var center: SIMD3<Float>

    var title: String {
        let w = String(format: "%.2f m", width)
        return kind == "door" ? "Door, \(w) wide" : "Opening, \(w) wide"
    }
}

enum DoorFinder {
    /// Every door and opening of each room, in room order.
    static func doors(in rooms: [CapturedRoom]) -> [ScanDoor] {
        var out: [ScanDoor] = []
        for (i, room) in rooms.enumerated() {
            for d in room.doors {
                var open: Bool?
                if case .door(let isOpen) = d.category { open = isOpen }
                out.append(ScanDoor(id: d.identifier.uuidString, roomIndex: i, kind: "door", isOpen: open,
                                    width: d.dimensions.x, center: center(of: d.transform)))
            }
            for o in room.openings {
                out.append(ScanDoor(id: o.identifier.uuidString, roomIndex: i, kind: "opening", isOpen: nil,
                                    width: o.dimensions.x, center: center(of: o.transform)))
            }
        }
        return out
    }

    /// The door or opening of room `roomIndex` nearest a spot on the floor plan (x, z only), when
    /// it's within `maxDistance` metres. A marker is set standing in or just beside the doorway.
    static func nearest(to position: [Float], roomIndex: Int, in doors: [ScanDoor], maxDistance: Float = 1.5) -> ScanDoor? {
        guard position.count >= 3 else { return nil }
        let p = SIMD2<Float>(position[0], position[2])
        let candidates = doors.filter { $0.roomIndex == roomIndex }
        let scored = candidates.map { ($0, simd_distance(p, SIMD2<Float>($0.center.x, $0.center.z))) }
        guard let best = scored.min(by: { $0.1 < $1.1 }), best.1 <= maxDistance else { return nil }
        return best.0
    }

    private static func center(of t: simd_float4x4) -> SIMD3<Float> {
        SIMD3<Float>(t.columns.3.x, t.columns.3.y, t.columns.3.z)
    }
}

/// Watches the phone's height to notice stairs. A walker holds the phone at a steady height, so a
/// change of more than a storey's worth that lasts means they went up or down a floor. When that
/// happens it reports where the climb started and ended, and which floor they are on now
/// (0 = where the scan started, 1 = one up, -1 = one down).
struct LevelWatcher {
    struct Climb {
        var start: SIMD3<Float>
        var startTime: Double
        var end: SIMD3<Float>
        var endTime: Double
        var up: Bool
        var level: Int
    }

    /// A storey is about 2.6-3 m; a half landing about 1.4 m. Hands move the phone well under 1 m.
    var threshold: Float = 1.7
    /// The new height has to hold this long before it counts (seconds).
    var settle: Double = 1.5

    private(set) var level = 0
    private var baseline: Float?
    private var lastLevelSample: (SIMD3<Float>, Double)?
    private var awaySince: Double?
    private var recent: [Float] = []

    /// Feed the camera position a few times a second. Returns a climb once it has settled.
    mutating func update(position p: SIMD3<Float>, time t: Double) -> Climb? {
        guard let base = baseline else {
            baseline = p.y
            lastLevelSample = (p, t)
            return nil
        }
        let dy = p.y - base
        if abs(dy) < 0.35 {
            // Still on this floor: follow slow drift and remember the last spot on the level.
            recent.append(p.y)
            if recent.count > 20 { recent.removeFirst() }
            baseline = recent.sorted()[recent.count / 2]
            lastLevelSample = (p, t)
            awaySince = nil
            return nil
        }
        guard abs(dy) >= threshold else {
            awaySince = nil           // on the stairs or a landing
            return nil
        }
        if awaySince == nil { awaySince = t }
        guard let since = awaySince, t - since >= settle else { return nil }
        let up = dy > 0
        level += up ? 1 : -1
        let start = lastLevelSample ?? (p, t)
        baseline = p.y
        recent = [p.y]
        lastLevelSample = (p, t)
        awaySince = nil
        return Climb(start: start.0, startTime: start.1, end: p, endTime: t, up: up, level: level)
    }

    /// Start fresh, e.g. after tracking was lost and the height can't be trusted.
    mutating func reset() {
        baseline = nil
        recent = []
        awaySince = nil
        lastLevelSample = nil
    }

    static func levelName(_ level: Int) -> String {
        switch level {
        case 0: return "Main floor"
        case 1: return "Upstairs"
        case -1: return "Basement"
        case let n where n > 1: return "Floor \(n + 1)"
        default: return "Lower level \(-level)"
        }
    }
}

/// Saved scans: read and change door links after the scan, then re-zip the package so an upload or
/// share carries the change.
enum DoorLinksStore {
    static func load(folder: URL, manifest: Manifest) -> [DoorLink] {
        let name = manifest.doorLinksFile ?? PackageFormat.doorLinksFile
        guard let data = try? Data(contentsOf: folder.appendingPathComponent(name)),
              let file = try? PackageFormat.decoder.decode(DoorLinksFile.self, from: data) else { return [] }
        return file.links
    }

    /// Writes doorlinks.json, points the manifest at it and lists it, then rebuilds the zip.
    static func save(_ links: [DoorLink], scan: ScanSummary, library: RoomLibrary) async throws {
        let folder = scan.folder
        let manifestURL = folder.appendingPathComponent(PackageFormat.manifestFile)
        var manifest = try PackageFormat.decoder.decode(Manifest.self, from: Data(contentsOf: manifestURL))
        let encoder = PackageFormat.encoder
        try encoder.encode(DoorLinksFile(links: links)).write(to: folder.appendingPathComponent(PackageFormat.doorLinksFile))
        manifest.doorLinksFile = PackageFormat.doorLinksFile
        if !manifest.files.contains(PackageFormat.doorLinksFile) {
            manifest.files = (manifest.files + [PackageFormat.doorLinksFile]).sorted()
        }
        try encoder.encode(manifest).write(to: manifestURL)
        let zip = library.exportsDir.appendingPathComponent("\(scan.id).zip")
        try await Task.detached(priority: .userInitiated) { try PackageWriter.zipFolder(folder, to: zip) }.value
        await MainActor.run { library.reload() }
    }

    /// Replace what the person said about one door: their pick wins over a marker for that door,
    /// voice links for other doors stay. `leadsTo == nil` clears it.
    static func setting(_ links: [DoorLink], door: ScanDoor, leadsTo: String?, roomIndex target: Int?, outside: Bool) -> [DoorLink] {
        var out = links.filter { !($0.doorId == door.id && ($0.source == .user || $0.source == .marked)) }
        if let leadsTo, !leadsTo.isEmpty {
            out.append(DoorLink(roomIndex: door.roomIndex, doorId: door.id, leadsTo: leadsTo, leadsToRoomIndex: target,
                                outside: outside, position: nil, source: .user, timestamp: nil))
        }
        return out
    }

    /// The link that counts for a door: the person's pick, then a marker, then voice.
    static func current(for door: ScanDoor, in links: [DoorLink]) -> DoorLink? {
        let mine = links.filter { $0.doorId == door.id }
        for source in [DoorLink.Source.user, .marked, .voice] {
            if let link = mine.last(where: { $0.source == source }) { return link }
        }
        return nil
    }
}
