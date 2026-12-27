import Foundation
import Observation

/// Things done while home couldn't be reached (a shopping item, a chore ticked, a request, where a
/// downloaded film was stopped), sent in order once home answers again.
///
/// Only harmless, "add a note" kinds of changes go here. Lights, locks, the garage and every other
/// device action are never queued: a command that fires hours later is unsafe.
@MainActor
@Observable
final class Outbox {
    static let shared = Outbox()

    struct Item: Codable, Identifiable, Hashable {
        var id = UUID()
        var path: String
        /// POST unless set (favorites use PUT and DELETE).
        var method: String?
        var body: Data?
        /// Shown on the Storage screen ("Sunscreen (shopping)"); nil for quiet ones like play progress.
        var label: String?
        var createdAt = Date()
        var attempts = 0
    }

    private(set) var items: [Item] = []
    private var owner = OfflineCache.owner
    var pending: Int { owner == OfflineCache.owner ? items.count : 0 }
    var visible: [Item] { owner == OfflineCache.owner ? items.filter { $0.label != nil } : [] }
    private var flushing = false
    private var generation = 0

    func shoppingItems(in listID: String) -> [Item] {
        guard HubClient.viewAs == nil else { return [] }
        return visible.filter { $0.path == "/v1/shopping/\(listID)/items" && $0.method == nil }
    }

    private var file: URL { OfflineCache.root.appendingPathComponent("outbox.json") }

    init() { load() }

    /// Send now, or keep it for later if home can't be reached. Returns false when it was queued.
    /// Other errors (not allowed, bad request) are thrown so the screen can say so.
    @discardableResult
    func send(_ path: String, _ body: [String: Any] = [:], label: String?) async throws -> Bool {
        try await sendOrQueue(path, body, label: label) != nil
    }

    /// A nil reply means queued. Shopping also needs to distinguish practice mode from a real save.
    func sendOrQueue(_ path: String, _ body: [String: Any], label: String?) async throws -> Data? {
        guard owner == OfflineCache.owner else { throw HubClient.HubError.cancelled }
        let started = generation
        let preview = HubClient.viewAs
        let data = try JSONSerialization.data(withJSONObject: body)
        do {
            let reply = try await HubClient.shared.raw("POST", path, body: data)
            guard generation == started, owner == OfflineCache.owner else { throw HubClient.HubError.cancelled }
            return reply
        } catch HubClient.HubError.unreachable {
            guard generation == started, owner == OfflineCache.owner else { throw HubClient.HubError.cancelled }
            guard preview == nil, HubClient.viewAs == nil else { throw HubClient.HubError.unreachable }
            items.append(Item(path: path, body: data, label: label))
            save()
            HomeStore.shared.markUnreachable()
            return nil
        }
    }

    /// Queue without trying first (used when we already know we're offline).
    func enqueue(_ path: String, _ body: [String: Any], label: String?) {
        guard owner == OfflineCache.owner, HubClient.viewAs == nil else { return }
        let data = try? JSONSerialization.data(withJSONObject: body)
        // Progress reports replace the earlier one for the same title.
        if label == nil { items.removeAll { $0.path == path && $0.label == nil } }
        items.append(Item(path: path, body: data, label: label))
        save()
    }

    /// A change to this person's favorites or settings made while home can't be reached. A later change to
    /// the same thing replaces the earlier one (star then un-star sends only the un-star).
    func enqueueSetting(_ method: String, _ path: String, _ body: [String: Any]?, label: String?) {
        guard owner == OfflineCache.owner, HubClient.viewAs == nil else { return }
        let data = body.flatMap { try? JSONSerialization.data(withJSONObject: $0) }
        items.removeAll { $0.path == path && $0.method != nil && $0.method != "PATCH" }
        items.append(Item(path: path, method: method, body: data, label: label))
        save()
    }

    func flush() async {
        guard owner == OfflineCache.owner, !flushing, !items.isEmpty else { return }
        flushing = true; defer { flushing = false }
        let started = generation
        var sent: [String] = []
        var failed = 0
        while let first = items.first, HubClient.viewAs == nil {
            let delivered: Bool
            do {
                let reply = try await HubClient.shared.raw(first.method ?? "POST", first.path, body: first.body)
                delivered = (try? HubClient.decoder.decode(ActionReply.self, from: reply))?.dryRun != true
            } catch HubClient.HubError.unreachable {
                break
            } catch HubClient.HubError.cancelled {
                break
            } catch {
                delivered = false
            }
            // A discard or owner change during the request must never consume the next person's item.
            guard started == generation, owner == OfflineCache.owner else { return }
            guard items.first?.id == first.id else { continue }
            if let label = first.label {
                if delivered { sent.append(label) } else { failed += 1 }
            }
            items.removeFirst()
            save()
        }
        if failed > 0 {
            HomeStore.shared.show("Some offline changes weren’t confirmed", "Check your changes before trying again.", isError: true)
        } else if !sent.isEmpty {
            HomeStore.shared.show("Home is back", sent.count == 1 ? "Sent: \(sent[0])" : "Sent \(sent.count) changes made offline")
        }
    }

    func discard(_ item: Item) { items.removeAll { $0.id == item.id }; save() }

    private func load() {
        items = (try? Data(contentsOf: file)).flatMap { try? JSONDecoder().decode([Item].self, from: $0) } ?? []
    }

    private func save() {
        guard owner == OfflineCache.owner else { return }
        if let d = try? JSONEncoder().encode(items) { OfflineCache.write(d, to: file) }
    }

    /// The owner changed: what was waiting belonged to someone else.
    func reset() {
        owner = OfflineCache.owner
        generation += 1
        items = []
    }
}
