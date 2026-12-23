import Foundation
import UIKit

/// Upload state per scan, kept in the scan's folder as `hub.json` (not part of the package, never zipped).
struct HubRecord: Codable, Hashable {
    var hubID: String
    var uploadedAt: Date
    /// Modification date of the zip that was sent: a newer zip (renamed, doors edited) shows "Send update".
    var zipModified: Date?
    var scan: HubScan?

    static let fileName = "hub.json"
}

/// Sends scans to the hub and follows their conversion. New scans go up on their own when the Thomas Creek app
/// is set up on this phone (switch in the scan's hub section); everything else is one tap.
@MainActor
final class HubSync: ObservableObject {
    enum State: Equatable {
        case idle
        case uploading(Double)
        case converting
        case ready
        case failed(String)
    }

    @Published private(set) var states: [String: State] = [:]
    @Published private(set) var records: [String: HubRecord] = [:]

    /// On by default: a finished scan is sent without a tap.
    var autoSend: Bool {
        get { UserDefaults.standard.object(forKey: "hubAutoSend") as? Bool ?? true }
        set { UserDefaults.standard.set(newValue, forKey: "hubAutoSend"); objectWillChange.send() }
    }

    var isSetUp: Bool { HouseLink.isSetUp }

    func state(_ scan: ScanSummary) -> State { states[scan.id] ?? (record(scan)?.scan.map(Self.state(of:)) ?? .idle) }

    func record(_ scan: ScanSummary) -> HubRecord? {
        if let r = records[scan.id] { return r }
        let url = scan.folder.appendingPathComponent(HubRecord.fileName)
        guard let data = try? Data(contentsOf: url), let r = try? PackageFormat.decoder.decode(HubRecord.self, from: data) else { return nil }
        records[scan.id] = r
        return r
    }

    /// The zip on the phone is newer than the one the hub has.
    func needsUpdate(_ scan: ScanSummary) -> Bool {
        guard let r = record(scan), let zip = scan.zipURL, let sent = r.zipModified else { return false }
        return (Self.modified(zip) ?? sent) > sent.addingTimeInterval(1)
    }

    private static func modified(_ url: URL) -> Date? {
        (try? url.resourceValues(forKeys: [.contentModificationDateKey]))?.contentModificationDate
    }

    private static func state(of s: HubScan) -> State {
        switch s.status {
        case "ready": .ready
        case "failed": .failed(s.message ?? "The hub couldn't turn this scan into rooms.")
        default: .converting
        }
    }

    /// New scans that were never sent (saved in the last hour), when auto-send is on.
    func sendNew(_ scans: [ScanSummary]) {
        guard autoSend, isSetUp else { return }
        for s in scans where record(s) == nil && states[s.id] == nil && s.createdAt.timeIntervalSinceNow > -3600 {
            send(s)
        }
    }

    /// Scans on this phone the hub has never had (older ones, from before Send to hub, included).
    func unsent(_ scans: [ScanSummary]) -> [ScanSummary] {
        // Read-only lookup: this runs while a view draws, so it must not touch @Published caches.
        scans.filter { scan in
            records[scan.id] == nil
                && !FileManager.default.fileExists(atPath: scan.folder.appendingPathComponent(HubRecord.fileName).path)
                && !Self.busy(states[scan.id])
        }
    }

    /// Send every unsent scan, one upload at a time so the phone and the Wi-Fi aren't swamped.
    func sendAll(_ scans: [ScanSummary], library: RoomLibrary) {
        let list = unsent(scans)
        guard !list.isEmpty else { return }
        for s in list { states[s.id] = .uploading(0) }
        Task {
            for s in list {
                states[s.id] = nil
                await send(s, library: library)?.value
            }
        }
    }

    private static func busy(_ state: State?) -> Bool {
        switch state {
        case .uploading, .converting: true
        default: false
        }
    }

    /// Starts the upload; the returned task ends when the upload does (following the conversion runs on its own).
    @discardableResult
    func send(_ scan: ScanSummary, library: RoomLibrary? = nil) -> Task<Void, Never>? {
        if case .uploading = states[scan.id] { return nil }
        guard let zip = scan.zipURL ?? library.flatMap({ try? $0.rebuildZip(scan) }) else {
            states[scan.id] = .failed("This scan has no zip to send. Open it again after the next save.")
            return nil
        }
        states[scan.id] = .uploading(0)
        let app = UIApplication.shared
        var bg = UIBackgroundTaskIdentifier.invalid
        bg = app.beginBackgroundTask(withName: "scan-upload") { app.endBackgroundTask(bg); bg = .invalid }
        let id = manifestID(scan) ?? scan.id
        return Task {
            defer { if bg != .invalid { app.endBackgroundTask(bg) } }
            do {
                let hub = try await HouseLink.upload(zip: zip, scanID: id, name: scan.name) { f in
                    self.states[scan.id] = .uploading(f)
                }
                save(scan, HubRecord(hubID: hub.id, uploadedAt: Date(), zipModified: Self.modified(zip), scan: hub))
                states[scan.id] = Self.state(of: hub)
                Task { await self.follow(scan) }
            } catch {
                states[scan.id] = .failed(error.localizedDescription)
            }
        }
    }

    /// Ask the hub until the conversion is done (about two minutes at most).
    func follow(_ scan: ScanSummary) async {
        guard let r = record(scan) else { return }
        for _ in 0..<60 {
            if let s = r.scan ?? records[scan.id]?.scan, s.status != "converting" { states[scan.id] = Self.state(of: s); return }
            try? await Task.sleep(nanoseconds: 2_000_000_000)
            do {
                let s = try await HouseLink.scan(r.hubID)
                var rec = records[scan.id] ?? r
                rec.scan = s
                save(scan, rec)
                states[scan.id] = Self.state(of: s)
                if s.status != "converting" { return }
            } catch {
                states[scan.id] = .failed(error.localizedDescription)
                return
            }
        }
    }

    /// Tell the hub what a door leads to; it converts again and answers with the new rooms.
    func setDoor(_ scan: ScanSummary, roomIndex: Int, doorID: String, leadsTo: String) async throws {
        guard var rec = record(scan) else { return }
        var links: [[String: Any]] = []
        for room in rec.scan?.rooms ?? [] {
            for d in room.doors where d.source == "user" && d.id != doorID {
                links.append(["room_index": d.roomIndex, "door_id": d.id, "leads_to": d.leadsTo ?? ""])
            }
        }
        let name = leadsTo.trimmingCharacters(in: .whitespacesAndNewlines)
        if !name.isEmpty { links.append(["room_index": roomIndex, "door_id": doorID, "leads_to": name]) }
        let s = try await HouseLink.setDoors(rec.hubID, links: links)
        rec.scan = s
        save(scan, rec)
        states[scan.id] = Self.state(of: s)
        await follow(scan)
    }

    private func save(_ scan: ScanSummary, _ rec: HubRecord) {
        records[scan.id] = rec
        if let data = try? PackageFormat.encoder.encode(rec) {
            try? data.write(to: scan.folder.appendingPathComponent(HubRecord.fileName), options: .atomic)
        }
    }

    private func manifestID(_ scan: ScanSummary) -> String? {
        let url = scan.folder.appendingPathComponent(PackageFormat.manifestFile)
        guard let data = try? Data(contentsOf: url), let m = try? PackageFormat.decoder.decode(Manifest.self, from: data) else { return nil }
        return m.id
    }
}
