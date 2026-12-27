import Foundation

// From ios/: swiftc -parse-as-library App/Core/Outbox.swift Tests/OutboxTests.swift -o /tmp/outbox-tests && /tmp/outbox-tests
// Only the queue is real. Storage and transport stay in this process.
enum OfflineCache {
    static var owner = "first"
    static var root: URL { URL(fileURLWithPath: "/dev/null") }
    static func write(_ data: Data, to url: URL) {}
}

struct ActionReply: Decodable { var dryRun: Bool? }

@MainActor
final class HubClient {
    static let shared = HubClient()
    static var viewAs: String?
    static let decoder: JSONDecoder = {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }()
    enum HubError: Error { case unreachable, cancelled, refused }
    var respond: () throws -> Data = { throw HubError.unreachable }
    func raw(_ method: String, _ path: String, body: Data?) async throws -> Data { try respond() }
}

@MainActor
final class HomeStore {
    static let shared = HomeStore()
    var error = false
    func markUnreachable() {}
    func show(_ title: String, _ detail: String?, isError: Bool = false) { error = isError }
}

@main
struct OutboxTests {
    @MainActor static func main() async throws {
        let queue = Outbox()
        let hub = HubClient.shared
        let path = "/v1/shopping/list1/items"
        let sent = try await queue.send(path, ["text": "Rice"], label: "Rice")
        precondition(!sent && queue.shoppingItems(in: "list1").count == 1)
        precondition(queue.shoppingItems(in: "list10").isEmpty)
        HubClient.viewAs = "preview"
        precondition(queue.shoppingItems(in: "list1").isEmpty)
        hub.respond = { fatalError("Sent during preview") }
        await queue.flush()
        HubClient.viewAs = nil
        hub.respond = { Data(#"{"dry_run":true}"#.utf8) }
        await queue.flush()
        precondition(queue.pending == 0 && HomeStore.shared.error)

        queue.enqueue(path, [:], label: "Rice")
        hub.respond = {
            queue.reset()
            queue.enqueue(path, [:], label: "Beans")
            return Data()
        }
        await queue.flush()
        precondition(queue.visible.map(\.label) == ["Beans"])
        hub.respond = { queue.reset(); throw HubClient.HubError.unreachable }
        do {
            try await queue.send(path, label: "Rice")
            fatalError("Queued after reassignment")
        } catch HubClient.HubError.cancelled {}
        precondition(queue.pending == 0)
        queue.enqueue(path, [:], label: "Tea")
        queue.enqueue(path, [:], label: "Rice")
        hub.respond = {
            OfflineCache.owner = "device"
            throw HubClient.HubError.refused
        }
        await queue.flush()
        precondition(queue.visible.isEmpty && queue.pending == 0)
        hub.respond = { fatalError("Replayed a revoked owner's changes") }
        OfflineCache.owner = "next"
        await queue.flush()
        queue.reset()
        precondition(queue.items.isEmpty)
        print("Outbox checks passed")
    }
}
