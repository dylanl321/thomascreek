import SwiftUI

/// "What you like to watch": the hub's taste profile for this person (or, for a parent, one child), which orders
/// the rows and picks the hero on every TV. The hub learns it and decides with it; this screen shows it and sends
/// the person's own choices back: More, Less, Forget, Not for me, Pause.
/// `GET/PATCH /v1/me/taste`, `POST /v1/me/taste/forget|hide`, or the same under `/v1/people/{id}/taste`.
struct TasteView: View {
    /// nil = the signed-in person; a child's id when a parent opens it.
    var personID: String?

    @Environment(HomeStore.self) private var store
    @State private var page: TasteProfile?
    @State private var problem: String?
    @State private var busy = false
    @State private var confirmForget = false

    private var base: String { personID.map { "/v1/people/\($0)/taste" } ?? "/v1/me/taste" }
    private var you: Bool { personID == nil }

    var body: some View {
        List {
            if let page {
                Section {
                    Text(page.summary)
                    if page.curatedBy == "ai" {
                        Label("Worded by the house AI", systemImage: "sparkles").font(.caption).foregroundStyle(Theme.dim)
                    }
                    Toggle(isOn: Binding(get: { !page.paused }, set: { on in Task { await change(["paused": !on]) } })) {
                        Label(you ? "Learn from what I watch" : "Learn from what they watch", systemImage: "brain")
                    }
                    .disabled(busy)
                } footer: {
                    Text(you ? "Only you can see this. It shapes the rows and the big picture at the top of every TV when you're picked as yourself."
                             : "Only parents can see a child's. It shapes their rows on every TV.")
                }

                if !page.genres.isEmpty {
                    Section("What \(you ? "you" : "they") watch most") {
                        ForEach(page.genres) { g in
                            LabeledContent(g.label) { Text("\(g.share)%").monospacedDigit() }
                        }
                        if let share = page.filmsShare {
                            LabeledContent("Films or series") {
                                Text(share >= 65 ? "Mostly films" : share <= 35 ? "Mostly series" : "Both")
                            }
                        }
                        if let when = page.whenLabel {
                            LabeledContent("Usually") { Text(when.capitalized) }
                        }
                    }
                }

                Section {
                    genreMenu("More of…", picked: page.more.map(\.genre), other: page.less.map(\.genre), key: "more")
                    genreMenu("Less of…", picked: page.less.map(\.genre), other: page.more.map(\.genre), key: "less")
                } header: { Text("Steer it") } footer: {
                    Text("Less of a genre keeps it out of the suggestions and the big picture, not out of the guide.")
                }

                if !page.titles.isEmpty {
                    Section {
                        ForEach(page.titles) { t in
                            HStack {
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(t.title)
                                    Text(line(t)).font(.caption).foregroundStyle(Theme.dim)
                                }
                                Spacer()
                                Menu {
                                    Button("Forget this one") { Task { await forget(t.key) } }
                                    Button("Not for me", role: .destructive) { Task { await hide(t.key, t.title, true) } }
                                } label: { Image(systemName: "ellipsis.circle") }
                            }
                        }
                        Button("Forget everything", role: .destructive) { confirmForget = true }
                    } header: { Text("Learned from") } footer: {
                        Text("Forget takes a title out of what the house learned. Continue watching keeps it.")
                    }
                }

                if !page.hidden.isEmpty {
                    Section("Never suggest") {
                        ForEach(page.hidden) { h in
                            HStack {
                                Text(h.title.isEmpty ? "A title" : h.title)
                                Spacer()
                                Button("Undo") { Task { await hide(h.key, h.title, false) } }.buttonStyle(.borderless)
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
        .navigationTitle(you ? "What you like to watch" : "\(page?.person.name ?? "Their") watching")
        .task { await load() }
        .refreshable { await load() }
        .confirmationDialog("Forget everything the house learned?", isPresented: $confirmForget, titleVisibility: .visible) {
            Button("Forget everything", role: .destructive) { Task { await forget(nil) } }
        } message: {
            Text("Rows go back to the house's picks until \(you ? "you watch" : "they watch") a few more things.")
        }
    }

    private func line(_ t: TasteProfile.Title) -> String {
        let plays = t.plays == 1 ? "Once" : "\(t.plays) times"
        let genres = (t.genres ?? []).prefix(2).joined(separator: ", ")
        return genres.isEmpty ? plays : "\(plays) · \(genres)"
    }

    private func genreMenu(_ title: String, picked: [String], other: [String], key: String) -> some View {
        Menu {
            ForEach(page?.choices ?? [], id: \.self) { g in
                Button {
                    var next = picked
                    if let i = next.firstIndex(of: g) { next.remove(at: i) } else { next.append(g) }
                    Task { await change([key: next]) }
                } label: {
                    if picked.contains(g) { Label(g.capitalized, systemImage: "checkmark") } else { Text(g.capitalized) }
                }
            }
        } label: {
            LabeledContent(title) {
                Text(picked.isEmpty ? "None" : picked.map(\.capitalized).joined(separator: ", ")).lineLimit(1)
            }
        }
        .disabled(busy)
    }

    private func load() async {
        do {
            page = try await HubClient.shared.get(base, as: TasteProfile.self)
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
            page = try await HubClient.shared.call(method, path, body: body, as: TasteProfile.self)
            store.show(done)
        } catch {
            store.show("Couldn't save that: \(error.localizedDescription)", isError: true)
        }
    }

    private func change(_ body: [String: Any]) async {
        await send("PATCH", base, body, done: "Saved. The TVs follow it next time they load.")
    }

    private func forget(_ key: String?) async {
        await send("POST", base + "/forget", key.map { ["key": $0] } ?? [:], done: key == nil ? "Forgot everything" : "Forgot it")
    }

    private func hide(_ key: String, _ title: String, _ hidden: Bool) async {
        await send("POST", base + "/hide", ["key": key, "title": title, "hidden": hidden],
                   done: hidden ? "It won't be suggested again" : "It can be suggested again")
    }
}
