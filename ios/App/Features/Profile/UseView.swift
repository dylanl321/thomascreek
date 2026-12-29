import SwiftUI

/// "What the house learned": what this person (or, for a parent, one child) uses most, what keeps showing and is
/// never opened, and the hub's "You never open X. Quiet it?" offers. The hub learns from taps on every screen
/// (lights, scenes, cameras and notices on the hub itself; rooms and TV rows from the apps) and orders Favorites,
/// rooms, cameras and TV rows with it. This screen shows it and sends the person's answers back.
/// `GET/PATCH /v1/me/use`, `POST /v1/me/use/forget|quiet`, or the same under `/v1/people/{id}/use`.
struct UseView: View {
    /// nil = the signed-in person; a child's id when a parent opens it.
    var personID: String?

    @Environment(HomeStore.self) private var store
    @State private var page: UseProfile?
    @State private var problem: String?
    @State private var busy = false
    @State private var confirmForget = false

    private var base: String { personID.map { "/v1/people/\($0)/use" } ?? "/v1/me/use" }
    private var you: Bool { personID == nil }

    var body: some View {
        List {
            if let page {
                if !page.offers.isEmpty {
                    Section {
                        ForEach(page.offers) { offer in
                            VStack(alignment: .leading, spacing: 8) {
                                Text(offer.ask)
                                Text(offer.why).font(.caption).foregroundStyle(Theme.dim)
                                HStack {
                                    Button("Quiet it") { Task { await quiet(offer.useKey, true) } }
                                        .buttonStyle(.borderedProminent)
                                    Button("Not now") { Task { await quiet(offer.useKey, false) } }
                                        .buttonStyle(.bordered)
                                }
                                .disabled(busy)
                            }
                            .padding(.vertical, 4)
                        }
                    } header: { Text("Quiet things \(you ? "you" : "they") never open?") } footer: {
                        Text("Safety alerts (smoke, leaks, the doorbell) always come through.")
                    }
                }

                Section {
                    Toggle(isOn: Binding(get: { !page.paused }, set: { on in Task { await pause(!on) } })) {
                        Label(you ? "Learn from what I use" : "Learn from what they use", systemImage: "hand.tap")
                    }
                    .disabled(busy)
                } footer: {
                    Text(you ? "Only you can see this. It fills Favorites and puts what you use first. Your own stars and order always win."
                             : "Only parents can see a child's. It puts what they use first on their screens.")
                }

                if !page.learned.isEmpty {
                    Section {
                        ForEach(page.learned) { item in
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(item.label)
                                    Text(kindLabel(item.kind)).font(.caption).foregroundStyle(Theme.dim)
                                }
                                Spacer()
                                Button("Forget") { Task { await forget(item.useKey) } }.buttonStyle(.borderless)
                            }
                        }
                        Button("Forget everything", role: .destructive) { confirmForget = true }
                    } header: { Text("Used most") }
                } else {
                    Section { Text("Nothing yet. It learns as \(you ? "you use" : "they use") the app and the TVs.").foregroundStyle(Theme.dim) }
                }

                if !page.sinking.isEmpty {
                    Section {
                        ForEach(page.sinking) { item in
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(item.label)
                                    Text(item.why).font(.caption).foregroundStyle(Theme.dim)
                                }
                                Spacer()
                                Button("Bring back") { Task { await forget(item.useKey) } }.buttonStyle(.borderless)
                            }
                        }
                    } header: { Text("Moved down") } footer: {
                        Text("Shown often and never opened, so it sits lower. Opening it once brings it back.")
                    }
                }

                if !page.quieted.isEmpty {
                    Section("Quieted") {
                        ForEach(page.quieted) { q in
                            HStack {
                                Text(label(for: q.useKey))
                                Spacer()
                                Button("Turn back on") { Task { await quiet(q.useKey, false) } }.buttonStyle(.borderless)
                            }
                        }
                    }
                }
            } else if let problem {
                Text(problem).foregroundStyle(Theme.dim)
            } else {
                ProgressView("Loading…")
            }
        }
        .navigationTitle("What the house learned")
        .task { await load() }
        .refreshable { await load() }
        .confirmationDialog("Forget everything the house learned from taps?", isPresented: $confirmForget,
                            titleVisibility: .visible) {
            Button("Forget everything", role: .destructive) { Task { await forget(nil) } }
        } message: {
            Text("Favorites and the order of rooms go back to the house's default until it learns again.")
        }
    }

    private func kindLabel(_ kind: String) -> String {
        switch kind {
        case "device": return "Device"
        case "room": return "Room"
        case "camera": return "Camera"
        case "scene": return "Scene"
        case "card": return "Home card"
        case "tv_row": return "TV row"
        case "notify": return "Notices"
        case "app": return "App"
        default: return kind.capitalized
        }
    }

    private func label(for key: String) -> String {
        let parts = key.split(separator: ":", maxSplits: 1).map(String.init)
        guard parts.count == 2 else { return key }
        return "\(kindLabel(parts[0])): \(parts[1].replacingOccurrences(of: "_", with: " "))"
    }

    private func load() async {
        do {
            page = try await HubClient.shared.get(base, as: UseProfile.self)
            problem = nil
        } catch {
            problem = "Couldn't load it: \(error.localizedDescription)"
        }
    }

    private func send(_ method: String, _ path: String, _ body: [String: Any], done: String) async {
        guard !busy else { return }
        busy = true
        defer { busy = false }
        do {
            page = try await HubClient.shared.call(method, path, body: body, as: UseProfile.self)
            store.show(done)
        } catch {
            store.show("Couldn't save that: \(error.localizedDescription)", isError: true)
        }
    }

    private func pause(_ paused: Bool) async {
        await send("PATCH", base, ["paused": paused], done: paused ? "Paused. Nothing new is learned." : "Learning again")
    }

    private func forget(_ key: String?) async {
        await send("POST", base + "/forget", key.map { ["use_key": $0] } ?? [:], done: key == nil ? "Forgot everything" : "Forgot it")
    }

    private func quiet(_ key: String, _ yes: Bool) async {
        await send("POST", base + "/quiet", ["use_key": key, "quiet": yes], done: yes ? "Quieted" : "Okay, it stays")
    }
}
