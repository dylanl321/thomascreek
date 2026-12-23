import SwiftUI

/// Systems › Device names (admins). The hub suggests a plain name for every device named after a model number; tick the
/// ones you want, edit any suggestion, and rename them all with one tap. Names go into Home Assistant, so every screen
/// (and Home Assistant itself) uses them. Recent renames can be changed back. The hub writes the suggestions
/// (hub/devnames.py); this screen only draws them.
struct DeviceNamesView: View {
    @Environment(HomeStore.self) private var store
    @State private var page: DeviceTidyPage?
    @State private var picked: Set<String> = []
    @State private var edits: [String: String] = [:]
    @State private var failed = false
    @State private var busy = false

    var body: some View {
        List {
            if let p = page {
                if p.rows.isEmpty {
                    Section {
                        Text("Every device has a plain name. New devices named after a model number show up here.")
                            .foregroundStyle(.secondary)
                    }
                } else {
                    Section {
                        ForEach(p.rows) { row in suggestionRow(row) }
                    } header: {
                        HStack {
                            Text("Suggested")
                            Spacer()
                            Button(picked.count == p.rows.count ? "None" : "All") {
                                picked = picked.count == p.rows.count ? [] : Set(p.rows.map(\.id))
                            }
                            .font(.caption)
                        }
                    } footer: {
                        Text("Nothing is renamed until you tap Rename. Swipe a row to stop suggesting it.")
                    }
                }
                if !p.done.isEmpty {
                    Section {
                        ForEach(p.done.prefix(20)) { d in
                            LabeledContent(d.new ?? d.id) { Text(d.old ?? "").font(.caption).foregroundStyle(.secondary) }
                                .swipeActions {
                                    Button("Change back") { Task { await undo([d.id]) } }.tint(.orange)
                                }
                        }
                    } header: { Text("Renamed") } footer: { Text("Swipe to change one back.") }
                }
            } else if failed {
                ContentUnavailableView("Can't reach home", systemImage: "icloud.slash", description: Text("Try again when you're connected."))
            } else {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .navigationTitle("Device names")
        .toolbar {
            if let p = page, !p.rows.isEmpty {
                ToolbarItem(placement: .bottomBar) {
                    Button { Task { await accept() } } label: {
                        Text(picked.isEmpty ? "Pick names to rename" : "Rename \(picked.count)")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(picked.isEmpty || busy)
                }
            }
        }
        .task { await load() }
        .refreshable { await refresh() }
    }

    private func suggestionRow(_ row: DeviceTidyPage.Row) -> some View {
        HStack(alignment: .top, spacing: 12) {
            Button { toggle(row.id) } label: {
                Image(systemName: picked.contains(row.id) ? "checkmark.circle.fill" : "circle")
                    .font(.title3)
                    .foregroundStyle(picked.contains(row.id) ? Color.accentColor : .secondary)
            }
            .buttonStyle(.plain)
            .accessibilityLabel(picked.contains(row.id) ? "Selected" : "Not selected")
            VStack(alignment: .leading, spacing: 4) {
                TextField("Name", text: Binding(get: { edits[row.id] ?? row.suggested },
                                                set: { edits[row.id] = $0; picked.insert(row.id) }))
                    .font(.body.weight(.semibold))
                    .textInputAutocapitalization(.sentences)
                Text("Now: \(row.current?.isEmpty == false ? row.current! : "no name")")
                    .font(.caption).foregroundStyle(.secondary)
                let detail = [row.room, row.why].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
                if !detail.isEmpty { Text(detail).font(.caption2).foregroundStyle(.secondary) }
            }
        }
        .padding(.vertical, 2)
        .swipeActions {
            Button("Don't suggest") { Task { await dismiss([row.id]) } }.tint(.gray)
        }
    }

    private func toggle(_ id: String) {
        if picked.contains(id) { picked.remove(id) } else { picked.insert(id) }
    }

    private func apply(_ p: DeviceTidyPage) {
        page = p
        let ids = Set(p.rows.map(\.id))
        picked = picked.intersection(ids)
        edits = edits.filter { ids.contains($0.key) }
        if let m = p.message { store.show(m, isError: !(p.failed ?? []).isEmpty) }
        if let f = p.failed?.first { store.show(f.reason, isError: true) }
    }

    private func accept() async {
        busy = true
        defer { busy = false }
        let ids = Array(picked)
        var names: [String: String] = [:]
        for id in ids { if let e = edits[id]?.trimmingCharacters(in: .whitespaces), !e.isEmpty { names[id] = e } }
        do {
            let p: DeviceTidyPage = try await HubClient.shared.post("/v1/devices/tidy/accept", ["ids": ids, "names": names])
            apply(p)
            await store.loadHome()
        } catch { store.show(error.localizedDescription, isError: true) }
    }

    private func dismiss(_ ids: [String]) async {
        do { apply(try await HubClient.shared.post("/v1/devices/tidy/dismiss", ["ids": ids])) }
        catch { store.show(error.localizedDescription, isError: true) }
    }

    private func undo(_ ids: [String]) async {
        do {
            apply(try await HubClient.shared.post("/v1/devices/tidy/undo", ["ids": ids]))
            await store.loadHome()
        } catch { store.show(error.localizedDescription, isError: true) }
    }

    private func refresh() async {
        do { apply(try await HubClient.shared.post("/v1/devices/tidy/refresh")); failed = false } catch { failed = page == nil }
    }

    private func load() async {
        do { apply(try await HubClient.shared.get("/v1/devices/tidy")); failed = false } catch { failed = true }
    }
}
