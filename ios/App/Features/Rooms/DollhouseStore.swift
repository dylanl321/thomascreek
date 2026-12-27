import CryptoKit
import Foundation

/// The dollhouse rooms of this house, which the hub keeps (hub/houserooms.py) because a real home's shape stays out of
/// the app and its repository. They are saved on this phone, so they open with no connection, like the app's own rooms.
///
/// The hub lists every file by its hash. A room shows once all of its files are here; until then its last version does.
@MainActor
@Observable
final class DollhouseStore {
    static let shared = DollhouseStore()

    private(set) var rooms: [DollhouseRoom] = []
    private var list: HouseRoomList?
    private var running: Task<Void, Never>?
    private var checkedAt: Date = .distantPast
    private var owner = ""
    private static let listFile = "rooms_list.json"

    private init() { loadSaved() }

    private func loadSaved() {
        owner = OfflineCache.owner
        checkedAt = .distantPast
        show(OfflineCache.loadFile(Self.listFile, kind: .kept, category: .house)
            .flatMap { try? JSONDecoder().decode(HouseRoomList.self, from: $0) })
    }

    private func show(_ new: HouseRoomList?) {
        list = new
        DollhouseHubFiles.set(Dictionary((new?.rooms ?? []).flatMap(\.files).map { ($0.path, Self.place($0)) }, uniquingKeysWith: { $1 }))
        rooms = (new?.rooms ?? []).compactMap { DollhouseCatalog.room($0) }
    }

    /// Get the rooms up to date. `quietly`: started by the app, so at most hourly and not over cellular unless this
    /// person lets downloads use it.
    func sync(quietly: Bool = false) async {
        if owner != OfflineCache.owner { loadSaved() }   // the phone changed hands
        if quietly {
            guard Date.now.timeIntervalSince(checkedAt) > 3600 else { return }
            if !AppSettings.downloadOnCellular, await HouseGuide.metered() { return }
        }
        guard HubClient.viewAs == nil else { return }
        if let running { await running.value; return }
        let t = Task { await self.run() }
        running = t
        await t.value
        running = nil
    }

    private func run() async {
        guard let new: HouseRoomList = try? await HubClient.shared.get("/v1/house-rooms") else { return }   // an older hub has none
        if new.version == list?.version, rooms.count == new.rooms.count { checkedAt = .now; return }
        var ready = new, whole = true
        ready.rooms = []
        for room in new.rooms {
            if await Self.fetch(room.files.filter { !Self.have($0) }) {
                ready.rooms.append(room)
            } else {
                whole = false
                // The last version stays until the new one is here whole.
                if let old = list?.rooms.first(where: { $0.id == room.id }) { ready.rooms.append(old) }
            }
        }
        if !whole { ready.version = "" }     // ask again next time
        guard let data = try? JSONEncoder().encode(ready) else { return }
        OfflineCache.storeFile(data, name: Self.listFile, kind: .kept, category: .house)
        let before = Set((list?.rooms ?? []).flatMap(\.files).map { Self.place($0).lastPathComponent })
        show(ready)
        if whole { checkedAt = .now }
        // A room on screen may still read its last version's files: those go at the next update.
        let keep = before.union(ready.rooms.flatMap(\.files).map { Self.place($0).lastPathComponent })
        for f in OfflineCache.allFiles(OfflineCache.dir(.kept, OfflineCache.Category.house.rawValue)) {
            let name = f.url.lastPathComponent
            if name.hasPrefix("room_"), !keep.contains(name) { try? FileManager.default.removeItem(at: f.url) }
        }
    }

    /// Where a file is on this phone. SceneKit goes by the ending, so it keeps its own.
    nonisolated private static func place(_ f: HouseRoomList.File) -> URL {
        OfflineCache.fileURL("room_\(f.sha).\((f.path as NSString).pathExtension)", kind: .kept, category: .house)
    }

    nonisolated private static func have(_ f: HouseRoomList.File) -> Bool {
        FileManager.default.fileExists(atPath: place(f).path)
    }

    /// True when every file arrived whole.
    nonisolated private static func fetch(_ files: [HouseRoomList.File]) async -> Bool {
        await withTaskGroup(of: Bool.self) { group in
            for f in files {
                group.addTask {
                    guard let d = try? await HubClient.shared.raw("GET", "/v1/house-rooms/file/\(f.sha)", timeout: 60),
                          SHA256.hash(data: d).map({ String(format: "%02x", $0) }).joined() == f.sha else { return false }
                    OfflineCache.storeFile(d, name: place(f).lastPathComponent, kind: .kept, category: .house)
                    return have(f)
                }
            }
            return await group.reduce(true) { $0 && $1 }
        }
    }
}

/// Which file on this phone a hub room's `Room/file` is. Models are read off the main thread, so this is behind a lock.
enum DollhouseHubFiles {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var files: [String: URL] = [:]

    static func set(_ new: [String: URL]) { lock.withLock { files = new } }
    static func url(_ relative: String) -> URL? { lock.withLock { files[relative] } }
}
