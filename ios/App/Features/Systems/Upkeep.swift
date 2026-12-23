import SwiftUI

/// House upkeep: the chores the hub moved off Home (a key that expires soon, a TV with an update waiting, a feature
/// to set up), what it is fixing right now, and what it fixed by itself this week. The hub decides what goes here
/// (hub/selffix.py); this screen draws GET /v1/upkeep. Admins get one reminder about it on Sunday morning.
struct UpkeepView: View {
    @Environment(Router.self) private var router
    @State private var data: UpkeepBody?
    @State private var failed = false

    var body: some View {
        List {
            if let b = data {
                Section {
                    VStack(alignment: .leading, spacing: 4) {
                        Text(b.summary).font(.subheadline.weight(.semibold)).foregroundStyle(Theme.fg)
                        if let next = Self.reminder(b.nextReminder) {
                            Text("Next reminder \(next).").font(.caption).foregroundStyle(Theme.dim)
                        }
                    }
                    .padding(.vertical, 2)
                }
                if !b.fixing.isEmpty {
                    Section("Being fixed now") {
                        ForEach(b.fixing) { f in
                            HStack(spacing: 10) {
                                ProgressView()
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(f.title).font(.subheadline)
                                    Text(f.label).font(.caption).foregroundStyle(Theme.dim)
                                }
                            }
                        }
                    }
                }
                ForEach(Self.groups(b.jobs, notes: b.notes ?? []), id: \.0) { group, jobs in
                    Section {
                        if let note = b.notes?.first(where: { $0.group == group }) {
                            Text(note.text).font(.subheadline).foregroundStyle(Theme.fg)
                        }
                        ForEach(jobs) { job in UpkeepJobRow(job: job) { open($0) } }
                    } header: { Text(group == "Hub" ? "To do" : group) }
                }
                if b.jobs.isEmpty {
                    Section("To do") {
                        Label("Nothing needs doing.", systemImage: "checkmark.circle").foregroundStyle(Theme.dim)
                    }
                }
                Section {
                    if b.fixed.isEmpty {
                        Text("Nothing this week.").foregroundStyle(Theme.dim)
                    }
                    ForEach(b.fixed) { FixRecordRow(fix: $0) }
                } header: { Text("Fixed this week") } footer: {
                    Text("Before telling anyone, the hub tries the fixes that delete nothing and are easy to undo, then looks again.")
                }
            } else if failed {
                Text("Couldn't reach the hub.").foregroundStyle(Theme.dim)
            } else {
                ProgressView().frame(maxWidth: .infinity)
            }
        }
        .scrollContentBackground(.hidden).background(Backdrop())
        .navigationTitle("House upkeep")
        .task { await load() }
        .refreshable { await load() }
    }

    private func load() async {
        do { data = try await HubClient.shared.get("/v1/upkeep"); failed = false } catch { failed = data == nil }
    }

    private func open(_ ref: String) {
        if let url = URL(string: ref) { router.open(url) }
    }

    /// Jobs by group, the hub's own first, in the order the hub sent them.
    /// A group with only a summary line (nothing to do there) still shows, so the line is seen.
    static func groups(_ jobs: [UpkeepJob], notes: [UpkeepNote] = []) -> [(String, [UpkeepJob])] {
        var order: [String] = []
        var by: [String: [UpkeepJob]] = [:]
        for j in jobs {
            if by[j.group] == nil { order.append(j.group) }
            by[j.group, default: []].append(j)
        }
        for n in notes where by[n.group] == nil {
            order.append(n.group)
            by[n.group] = []
        }
        order.sort { ($0 == "Hub" ? 0 : 1) < ($1 == "Hub" ? 0 : 1) }
        return order.map { ($0, by[$0] ?? []) }
    }

    static func reminder(_ iso: String?) -> String? {
        guard let iso, let d = ISO8601DateFormatter().date(from: iso) else { return nil }
        return d.formatted(.dateTime.weekday(.wide).hour().minute())
    }
}

private struct UpkeepJobRow: View {
    let job: UpkeepJob
    let open: (String) -> Void
    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline) {
                Image(systemName: job.level == "bad" ? "exclamationmark.triangle.fill" : "wrench.and.screwdriver")
                    .foregroundStyle(job.level == "bad" ? Theme.crit : Theme.warn)
                Text(job.title).font(.subheadline.weight(.medium)).foregroundStyle(Theme.fg)
            }
            if !job.why.isEmpty { Text(job.why).font(.caption).foregroundStyle(Theme.dim) }
            HStack(spacing: 14) {
                if let ref = job.ref { Button("Open") { open(ref) }.buttonStyle(.borderless) }
                if let why = job.whyRef { Button("Why?") { open(why) }.buttonStyle(.borderless) }
            }
            .font(.caption.weight(.semibold))
        }
        .padding(.vertical, 2)
    }
}

private struct FixRecordRow: View {
    let fix: FixRecord
    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            HStack {
                Image(systemName: fix.ok ? "checkmark.circle.fill" : "xmark.circle")
                    .foregroundStyle(fix.ok ? Theme.accent : Theme.dim)
                Text(fix.title.isEmpty ? fix.label : fix.title).font(.subheadline)
                Spacer()
                if fix.area == "media" { Pill(text: "Media", color: Theme.dim) }
            }
            Text(fix.words).font(.caption).foregroundStyle(Theme.fg).lineLimit(3)
            Text("\(fix.by == "hub" ? "By itself" : "By an admin") · \(fix.date.formatted(date: .abbreviated, time: .shortened))")
                .font(.caption2).foregroundStyle(Theme.dim)
        }
    }
}
