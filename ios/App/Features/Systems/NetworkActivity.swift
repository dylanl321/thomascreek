import SwiftUI

/// "Home network": what used the internet, in plain words. The hub reads the Firewalla's flows, sums them per
/// device and kind of traffic, flags what stands out and has the house AI write a short summary; this screen shows
/// it, lets the person switch between the views they may open (whole house for an admin, their own devices, each
/// child's) and ask a question about it.
/// `GET /v1/network/activity` (fast), then `/v1/network/activity/summary` (the words), `POST /v1/network/ask`.
struct NetworkActivityView: View {
    /// nil = the hub's default (whole house for an admin, your own devices otherwise).
    @State var view: String?
    @State private var period = "24h"
    @State private var page: NetworkActivity?
    @State private var problem: String?
    @State private var question = ""
    @State private var answer: NetworkAnswer?
    @State private var asking = false

    private static let periods = [("1h", "Hour"), ("24h", "Day"), ("7d", "Week")]

    var body: some View {
        List {
            if let page {
                Section {
                    if let views = page.views, views.count > 1 {
                        Picker("Showing", selection: Binding(get: { page.scope.id }, set: { v in view = v; Task { await load() } })) {
                            ForEach(views) { Text($0.title).tag($0.id) }
                        }
                    }
                    Picker("Period", selection: Binding(get: { period }, set: { p in period = p; Task { await load() } })) {
                        ForEach(Self.periods, id: \.0) { Text($0.1).tag($0.0) }
                    }
                    .pickerStyle(.segmented)
                }

                Section {
                    if let s = page.summary {
                        Text(s.headline).font(.headline)
                        Text(s.text)
                        ForEach(s.points, id: \.self) { p in Label(p, systemImage: "arrow.right.circle").font(.subheadline) }
                        Label(s.by == "ai" ? "Written by the house AI" : (s.note ?? "Written by the hub's plain rules"),
                              systemImage: s.by == "ai" ? "sparkles" : "list.bullet")
                            .font(.caption).foregroundStyle(Theme.dim)
                    } else {
                        HStack { ProgressView(); Text("Putting it into words…").foregroundStyle(Theme.dim) }
                    }
                } header: { Text(page.scope.title) } footer: {
                    Text(totalsLine(page))
                }

                Section {
                    HStack {
                        TextField("Ask, e.g. What was the big upload?", text: $question)
                            .submitLabel(.send).onSubmit { Task { await ask() } }
                        if asking { ProgressView() } else {
                            Button("Ask") { Task { await ask() } }.disabled(question.trimmingCharacters(in: .whitespaces).count < 2)
                        }
                    }
                    if let answer {
                        Text(answer.answer)
                        if answer.by != "ai" { Text("Plain rules").font(.caption).foregroundStyle(Theme.dim) }
                    }
                }

                Section("What stands out") {
                    if page.flags.isEmpty {
                        Text("Nothing stands out.").foregroundStyle(Theme.dim)
                    }
                    ForEach(page.flags) { f in
                        Label {
                            Text(f.text)
                        } icon: {
                            Image(systemName: f.level == "bad" ? "exclamationmark.octagon.fill" : f.level == "warn" ? "exclamationmark.triangle.fill" : "info.circle")
                                .foregroundStyle(f.level == "bad" ? Theme.crit : f.level == "warn" ? Theme.warn : Theme.dim)
                        }
                    }
                }

                if !page.categories.isEmpty {
                    Section("Kinds of traffic") {
                        ForEach(page.categories) { c in
                            VStack(alignment: .leading, spacing: 4) {
                                LabeledContent(c.label) { Text(c.size).monospacedDigit() }
                                ProgressView(value: min(1, max(0.01, c.share))).tint(Theme.accent)
                            }
                        }
                    }
                }

                if !page.devices.isEmpty {
                    Section("Busiest devices") {
                        ForEach(page.devices.prefix(15)) { d in
                            VStack(alignment: .leading, spacing: 2) {
                                LabeledContent(d.name) { Text(d.size).monospacedDigit() }
                                let line = deviceLine(d)
                                if !line.isEmpty { Text(line).font(.caption).foregroundStyle(Theme.dim) }
                            }
                        }
                    }
                }

                if !page.sites.isEmpty {
                    Section {
                        ForEach(page.sites.prefix(10)) { s in LabeledContent(s.domain) { Text(s.size).monospacedDigit() } }
                    } header: { Text("Busiest sites") } footer: {
                        Text(page.scope.kind == "house"
                             ? "From the house Firewalla's largest flows. Another grown-up's own devices show only how much they used."
                             : "From the house Firewalla's largest flows.")
                    }
                }
            } else if problem == nil {
                HStack { ProgressView(); Text("Reading the network…").foregroundStyle(Theme.dim) }
            }
        }
        .scrollContentBackground(.hidden).background(Backdrop())
        .navigationTitle("Home network")
        .loadFailure(problem) { await load() }
        .task { await load() }
        .refreshable { await load(fresh: true) }
    }

    private func query(fresh: Bool = false) -> [String: String] {
        var q = ["period": period]
        if let view { q["view"] = view }
        if fresh { q["fresh"] = "true" }
        return q
    }

    private func load(fresh: Bool = false) async {
        answer = nil
        let got = await hubLoad { try await HubClient.shared.get("/v1/network/activity", query(), as: NetworkActivity.self) }
        if let v = got.value { page = v }
        problem = got.failure
        guard got.value != nil else { return }
        let worded = await hubLoad {
            try await HubClient.shared.get("/v1/network/activity/summary", query(fresh: fresh), as: NetworkActivity.self, timeout: 30)
        }
        if let v = worded.value, v.scope.id == page?.scope.id, v.period == period { page = v }
    }

    private func ask() async {
        let q = question.trimmingCharacters(in: .whitespacesAndNewlines)
        guard q.count >= 2, !asking else { return }
        asking = true
        defer { asking = false }
        var body: [String: Any] = ["question": q, "period": period]
        if let id = page?.scope.id { body["view"] = id }
        let got = await hubLoad { try await HubClient.shared.call("POST", "/v1/network/ask", body: body, as: NetworkAnswer.self) }
        if let a = got.value { answer = a } else if let f = got.failure { answer = NetworkAnswer(answer: f, by: "rules") }
    }

    private func totalsLine(_ p: NetworkActivity) -> String {
        var parts = ["\(p.totals.size) used", "\(p.totals.devices) device\(p.totals.devices == 1 ? "" : "s")"]
        if let b = p.totals.blocked, b > 0 { parts.append("\(b.formatted()) blocked connections") }
        if let b = p.totals.inboundBlocked, b > 0 { parts.append("\(b.formatted()) blocked tries from outside") }
        if p.partial == true { parts.append("part of Firewalla's answer is missing") }
        return parts.joined(separator: " · ")
    }

    private func deviceLine(_ d: NetworkActivity.Device) -> String {
        var parts: [String] = []
        if let o = d.owner { parts.append(o) }
        if d.private == true {
            parts.append("details are theirs")
        } else {
            parts += (d.categories ?? []).map(\.label)
            let sites = (d.sites ?? []).prefix(2).map(\.domain)
            if !sites.isEmpty { parts.append(sites.joined(separator: ", ")) }
        }
        if d.up > d.down { parts.append("mostly sending out") }
        return parts.joined(separator: " · ")
    }
}
