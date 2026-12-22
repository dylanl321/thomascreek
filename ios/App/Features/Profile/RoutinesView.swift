import SwiftUI

/// Profile › Digest and routines. Everyone: their evening digest and its switches. Grown-ups also: the quiet-notice
/// roll-up, the routines the house runs (who turned each on, pause, remove) and the ones it is offering.
/// The hub learns the habits and words everything (hub/routines.py, hub/digest.py); this screen only draws it.
struct RoutinesView: View {
    @Environment(HomeStore.self) private var store
    @State private var page: RoutinesPage?
    @State private var digest: DigestPage?
    @State private var failed = false
    @State private var busy: String?

    var body: some View {
        List {
            if let d = digest {
                digestSection(d)
            }
            if store.role.isGrownUp, let p = page {
                if !p.suggestions.isEmpty {
                    Section {
                        ForEach(p.suggestions) { s in suggestionRow(s) }
                    } header: { Text("Offered") } footer: {
                        Text("Nothing changes until a grown-up taps Make it automatic.")
                    }
                }
                Section {
                    if p.routines.isEmpty {
                        Text("No routines yet. When the family does the same thing at the same time most days, the house offers to do it.")
                            .foregroundStyle(.secondary)
                    }
                    ForEach(p.routines) { r in routineRow(r) }
                } header: { Text("Routines") } footer: {
                    Text(p.neverIncludes ?? "Locks, garage doors and ovens are never suggested.")
                }
            }
            if failed && digest == nil {
                ContentUnavailableView("Can't reach home", systemImage: "icloud.slash", description: Text("Try again when you're connected."))
            } else if digest == nil {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .navigationTitle(store.role.isGrownUp ? "Digest and routines" : "My digest")
        .task { await load() }
        .refreshable { await load() }
    }

    // MARK: Digest

    @ViewBuilder
    private func digestSection(_ d: DigestPage) -> some View {
        if let dg = d.digest {
            Section {
                VStack(alignment: .leading, spacing: 6) {
                    Text(dg.title).font(.headline)
                    if let detail = dg.detail, !detail.isEmpty { Text(detail).font(.subheadline).foregroundStyle(.secondary) }
                    ForEach(dg.items, id: \.self) { row in
                        LabeledContent(row.title) { Text(row.value).multilineTextAlignment(.trailing) }
                            .font(.subheadline)
                    }
                }
                .padding(.vertical, 4)
            } header: { Text(dg.day == Self.today ? "Tonight's digest" : "Last digest") }
        }
        Section {
            Toggle("Daily digest", isOn: setting(\.digest, "digest"))
            Toggle("Send it as a notification", isOn: setting(\.digestPush, "digest_push"))
                .disabled(!d.settings.digest)
            if store.role.isGrownUp {
                Toggle("Roll up quiet alerts", isOn: setting(\.rollup, "rollup"))
            }
        } footer: {
            Text(digestFooter(d))
        }
    }

    private func digestFooter(_ d: DigestPage) -> String {
        var s = "Each evening at \(Self.clock(d.time ?? "19:30")), a short note on your day, made only from what you can see in the app."
        if store.role.isGrownUp {
            let times = (d.rollupTimes ?? []).map(Self.clock).joined(separator: " and ")
            s += " Roll up keeps quiet alerts (servers, app updates, new devices) in the inbox and sends them as one notification"
            s += times.isEmpty ? "." : " at \(times) and with the digest."
            s += " Doorbell, doors, cameras, weather and anything urgent always come at once."
            if let n = d.waiting, n > 0 { s += " \(n) waiting now." }
        }
        return s
    }

    private func setting(_ key: WritableKeyPath<DigestPage.Settings, Bool>, _ name: String) -> Binding<Bool> {
        Binding(get: { digest?.settings[keyPath: key] ?? false },
                set: { on in
                    digest?.settings[keyPath: key] = on
                    Task {
                        do { digest = try await HubClient.shared.post("/v1/digest/settings", [name: on]) }
                        catch { store.show(error.localizedDescription, isError: true); await load() }
                    }
                })
    }

    // MARK: Routines

    private func suggestionRow(_ s: RoutinesPage.Routine) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(s.title).font(.body.weight(.semibold))
            if let d = s.detail { Text(d).font(.subheadline).foregroundStyle(.secondary) }
            HStack {
                Button("Make it automatic") { Task { await change("/v1/routines/suggestions/\(s.id)/accept", "POST", s.id) } }
                    .buttonStyle(.borderedProminent)
                Button("No thanks") { Task { await change("/v1/routines/suggestions/\(s.id)/dismiss", "POST", s.id) } }
                    .buttonStyle(.bordered)
            }
            .disabled(busy != nil)
        }
        .padding(.vertical, 4)
    }

    private func routineRow(_ r: RoutinesPage.Routine) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Toggle(isOn: Binding(get: { r.enabled ?? true },
                                 set: { on in Task { await change("/v1/routines/\(r.id)", "PATCH", r.id, ["enabled": on]) } })) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(r.title)
                    Text(r.when ?? r.time).font(.caption).foregroundStyle(.secondary)
                }
            }
            if let who = r.acceptedByName {
                Text("Turned on by \(who)" + (r.acceptedAt.map { " on " + Date(timeIntervalSince1970: $0).formatted(date: .abbreviated, time: .omitted) } ?? ""))
                    .font(.caption).foregroundStyle(.secondary)
            }
            if let last = r.lastRun, let res = r.lastResult {
                Text("Last ran \(Self.short(last)): \(res)").font(.caption).foregroundStyle(.secondary)
            }
            if let why = r.pausedReason { Text(why).font(.caption).foregroundStyle(.orange) }
        }
        .swipeActions {
            Button(role: .destructive) { Task { await change("/v1/routines/\(r.id)", "DELETE", r.id) } } label: {
                Label("Remove", systemImage: "trash")
            }
        }
    }

    private func change(_ path: String, _ method: String, _ id: String, _ body: [String: Any]? = nil) async {
        busy = id
        defer { busy = nil }
        do {
            let p: RoutinesPage = try await HubClient.shared.call(method, path, body: body ?? [:])
            page = p
            if let m = p.message { store.show(m) }
            store.refreshSmart()
        } catch { store.show(error.localizedDescription, isError: true) }
    }

    private func load() async {
        do { digest = try await HubClient.shared.get("/v1/digest"); failed = false } catch { failed = true }
        if store.role.isGrownUp {
            page = try? await HubClient.shared.get("/v1/routines")
        }
    }

    private static var today: String {
        let f = DateFormatter(); f.dateFormat = "yyyy-MM-dd"; return f.string(from: Date())
    }

    /// "19:30" -> "7:30 PM"
    private static func clock(_ hhmm: String) -> String {
        let parts = hhmm.split(separator: ":").compactMap { Int($0) }
        guard parts.count == 2 else { return hhmm }
        var c = DateComponents(); c.hour = parts[0]; c.minute = parts[1]
        guard let d = Calendar.current.date(from: c) else { return hhmm }
        return d.formatted(date: .omitted, time: .shortened)
    }

    /// "2026-12-16T22:30:00-05:00" -> "Dec 16, 10:30 PM"
    private static func short(_ iso: String) -> String {
        guard let d = ISO8601DateFormatter().date(from: iso) else { return iso }
        return d.formatted(date: .abbreviated, time: .shortened)
    }
}
