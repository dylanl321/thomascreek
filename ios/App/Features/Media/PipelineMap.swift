import SwiftUI

// The media pipeline as a living map (Dylan, Dec 23 2026: "visually see", "where they are broken", "fix common things
// in one spot", "premium feeling and magical"). Titles flow down a river of seven steps, from Asked for to Ready to
// watch. A broken step pulses and the river after it goes quiet; tap any step, problem or title to see why and fix it
// there. The hub decides everything (steps, words, problems, fixes: GET /v1/admin/pipeline); this screen only draws it.
// The admin web page draws the same map with the same words (api/media-pipeline-contract.md in the project files).
// Before the hub has the map route, or for an adult who isn't an admin, the old lists (PipelineView) show instead.

extension Notification.Name { static let pipelineChanged = Notification.Name("tc.pipelineChanged") }

// MARK: - Look: colours, words and icons for the shared status words and steps

enum PipeLook {
    static func color(_ status: String?) -> Color {
        switch status {
        case "ok", "moving", "done": Theme.accent
        case "slow", "waiting", "warn": Theme.warn
        case "stuck", "bad": Theme.crit
        default: Theme.dim
        }
    }

    /// The hub's step names win; these are only for a step it sent without one.
    static func word(_ status: String?) -> String {
        switch status {
        case "ok": "Flowing"
        case "slow": "Slow"
        case "stuck": "Stuck"
        case "off": "Off"
        default: "Can't see"
        }
    }

    static func titleWord(_ status: String?) -> String {
        switch status {
        case "moving": "Moving"
        case "waiting": "Waiting"
        case "slow": "Slow"
        case "stuck": "Stuck"
        case "done": "Done"
        default: word(status)
        }
    }

    static let order = ["ask", "find", "fetch", "bring", "file", "library", "watch"]

    static func name(_ step: String?) -> String {
        switch step {
        case "ask": "Asked for"
        case "find": "Finding a copy"
        case "fetch": "Downloading"
        case "bring": "Coming home"
        case "file": "Filing it"
        case "library": "On Plex"
        case "watch": "Ready to watch"
        default: step?.capitalized ?? "Step"
        }
    }

    static func icon(_ step: String?) -> String {
        switch step {
        case "ask": "hand.raised.fill"
        case "find": "magnifyingglass"
        case "fetch": "arrow.down.circle.fill"
        case "bring": "house.fill"
        case "file": "folder.fill"
        case "library": "play.rectangle.fill"
        case "watch": "tv.fill"
        default: "circle.fill"
        }
    }

    static func severityRank(_ i: PipelineIssue) -> Int {
        switch i.severity ?? i.status {
        case "bad", "stuck": 0
        case "warn", "slow": 1
        default: 2
        }
    }

    static func ago(_ epoch: Double?) -> String? {
        guard let epoch, epoch > 0 else { return nil }
        let d = Date(timeIntervalSince1970: epoch)
        if abs(d.timeIntervalSinceNow) < 45 { return "just now" }
        return d.formatted(.relative(presentation: .named))
    }

    static func bytes(_ b: Double?) -> String? {
        guard let b, b > 0 else { return nil }
        return ByteCountFormatter.string(fromByteCount: Int64(b), countStyle: .file)
    }

    static func eta(_ s: Double?) -> String? {
        guard let s, s > 0 else { return nil }
        if s < 90 { return "under 2 min left" }
        if s < 3600 { return "\(Int(s / 60)) min left" }
        if s < 86_400 { return String(format: "%.1f h left", s / 3600) }
        return "\(Int(s / 86_400)) days left"
    }
}

// MARK: - Model

@Observable @MainActor
final class PipelineModel {
    var map: PipelineMap?
    var error: String?
    /// The hub has no map route yet (404), or this person isn't an admin (403): show the old lists.
    var legacy = false
    var checking = false
    /// Set when the map is only on the hub's home-only admin routes and this phone is away from home.
    var awayNote: String?
    /// The app routes work away from home; a hub that only has the admin ones (home only) gets those.
    private var admin = false
    /// Previews draw a fixed map and never call the hub.
    private var frozen = false

    init() {}
    init(preview: PipelineMap) { map = preview; frozen = true }

    /// "" is the map itself; "title/<key>", "recheck" and "fix" the rest.
    func path(_ leaf: String) -> String {
        if admin { return leaf.isEmpty ? "/v1/admin/pipeline" : "/v1/admin/pipeline/" + leaf }
        return "/v1/pipeline/" + (leaf.isEmpty ? "map" : leaf)
    }
    /// A short line after a fix ran ("Removed 140 torrents, 819 GB free").
    var toast: Toast?

    struct Toast: Equatable, Identifiable {
        let id = UUID(); let text: String; let ok: Bool
    }

    func load() async {
        if frozen { return }
        do {
            let m: PipelineMap = try await HubClient.shared.get(path(""))
            if m.version == nil || m.version != map?.version || m.checkedAt != map?.checkedAt {
                withAnimation(.smooth(duration: 0.6)) { map = m }
            }
            error = nil; awayNote = nil
        } catch let e as HubClient.HubError {
            switch e {
            case .server(404, _) where !admin:
                admin = true
                await load()
            case .server(404, _), .forbidden:
                legacy = true
            case .unreachable where admin && map == nil:
                awayNote = "The live map opens on home Wi-Fi for now. These lists work from anywhere."
                legacy = true
            default:
                if map == nil { error = e.errorDescription }
            }
        } catch {
            if map == nil { self.error = error.localizedDescription }
        }
    }

    /// Read everything again now (seedbox, SeedSync, the arrs, Plex), not at the next 60 s round.
    func recheck() async {
        checking = true
        defer { checking = false }
        do {
            let m: PipelineMap = try await HubClient.shared.post(path("recheck"))
            withAnimation(.smooth(duration: 0.6)) { map = m }
            show("Checked every step just now", ok: true)
        } catch {
            await load()
            if let e = error as? HubClient.HubError, case .server(404, _) = e { return }
            show(error.localizedDescription, ok: false)
        }
    }

    /// Fixes live on the hub's home-only admin routes (they change the seedbox, SeedSync and the arrs), so they run
    /// from home Wi-Fi; away from home the hub web page's "Why?" does the same.
    private let fixPath = "/v1/admin/pipeline/fix"

    /// What a fix would do, before the press (the hub's dry run): a summary, the list it would touch, and for a
    /// danger fix the token that ties a yes to exactly that list. Nil when the hub can't say.
    func preview(_ fix: PipelineFix, issue: String?, title: String?) async -> PipelineFixReply? {
        try? await HubClient.shared.post(fixPath, body(fix, issue, title, dry: true), as: PipelineFixReply.self)
    }

    /// Runs a fix to the end: sends it (with a danger fix's token), follows a running fix step by step through
    /// `progress`, then says how it went and reads the map again.
    @discardableResult
    func run(_ fix: PipelineFix, issue: String?, title: String?, token: String? = nil,
             progress: @escaping (PipelineFixReply) -> Void = { _ in }) async -> Bool {
        do {
            var b = body(fix, issue, title, dry: false)
            if let token { b["confirm"] = token }
            var r: PipelineFixReply = try await HubClient.shared.post(
                fixPath, b, confirm: fix.asksFirst ? (fix.label ?? "Fix the media pipeline") : nil)
            progress(r)
            var polls = 0
            while r.state == "running", let id = r.run, polls < 160 {      // about four minutes
                try await Task.sleep(for: .seconds(1.5))
                polls += 1
                r = try await HubClient.shared.get("/v1/admin/pipeline/fix/runs/" + id)
                progress(r)
            }
            if r.state == "needs_confirm" {
                show(r.confirm ?? "That fix needs a yes first.", ok: false)
                return false
            }
            let ok = r.state == "done" || r.state == "running" || (r.state == nil && (r.ok ?? true))
            show(r.message ?? (r.state == "running" ? "Still working on it" : ok ? "Done" : "That didn't work"), ok: ok)
            await load()
            return ok
        } catch HubClient.HubError.unreachable {
            show("Fixes run on home Wi-Fi for now. Away from home, use Why? on the hub web page.", ok: false)
            return false
        } catch {
            show(error.localizedDescription, ok: false)
            return false
        }
    }

    private func body(_ fix: PipelineFix, _ issue: String?, _ title: String?, dry: Bool) -> [String: Any] {
        var b: [String: Any] = ["fix": fix.id]
        if let issue { b["issue"] = issue }
        if let title { b["title"] = title }
        if dry { b["dry_run"] = true }
        return b
    }

    private func show(_ text: String, ok: Bool) {
        withAnimation(.spring(duration: 0.4)) { toast = Toast(text: text, ok: ok) }
        let t = toast
        Task { [weak self] in
            try? await Task.sleep(for: .seconds(4))
            if self?.toast == t { withAnimation(.easeOut) { self?.toast = nil } }
        }
    }

    // Lookups the views share.
    var steps: [PipelineStep] {
        guard let m = map else { return [] }
        return m.steps.sorted { (PipeLook.order.firstIndex(of: $0.id) ?? 99) < (PipeLook.order.firstIndex(of: $1.id) ?? 99) }
    }
    func step(_ id: String?) -> PipelineStep? { map?.steps.first { $0.id == id } }
    func issue(_ id: String?) -> PipelineIssue? { map?.issues.first { $0.id == id } }
    func titles(at step: String) -> [PipelineTitle] {
        (map?.titles ?? []).filter { $0.step == step }.sorted { rank($0) < rank($1) }
    }
    func titles(of issue: PipelineIssue) -> [PipelineTitle] {
        let all = map?.titles ?? []
        if !issue.titleKeys.isEmpty { return all.filter { issue.titleKeys.contains($0.key) } }
        return all.filter { $0.issue == issue.id || issue.titles.contains($0.name) }
    }
    var sortedIssues: [PipelineIssue] {
        (map?.issues ?? []).sorted { (PipeLook.severityRank($0), -($0.count ?? 0)) < (PipeLook.severityRank($1), -($1.count ?? 0)) }
    }
    private func rank(_ t: PipelineTitle) -> Int {
        switch t.status { case "stuck": 0; case "slow": 1; case "moving": 2; case "waiting": 3; default: 4 }
    }
}

enum PipeSheet: Identifiable, Hashable {
    case step(String), issue(String), title(String)
    var id: String {
        switch self { case .step(let s): "s:" + s; case .issue(let s): "i:" + s; case .title(let s): "t:" + s }
    }
}

// MARK: - Screen

/// Systems → Media pipeline.
struct PipelineMapScreen: View {
    @State var model = PipelineModel()
    @State private var sheet: PipeSheet?
    @State private var query = ""

    var body: some View {
        Group {
            if model.legacy {
                PipelineView().safeAreaInset(edge: .top) {
                    if let note = model.awayNote {
                        Label(note, systemImage: "house").font(.footnote).foregroundStyle(Theme.dim)
                            .padding(12).frame(maxWidth: .infinity, alignment: .leading)
                            .background(.bar)
                    }
                }
            }
            else { content }
        }
        .navigationTitle("Media pipeline")
        .task { while !Task.isCancelled { await model.load(); try? await Task.sleep(for: .seconds(30)) } }
        .onReceive(NotificationCenter.default.publisher(for: .pipelineChanged)) { _ in Task { await model.load() } }
    }

    private var content: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                if let m = model.map {
                    PulseHeader(map: m, checking: model.checking) { Task { await model.recheck() } }
                    WhereIsIt(query: $query, titles: m.titles) { sheet = .title($0.key) }
                    if !model.sortedIssues.isEmpty {
                        VStack(alignment: .leading, spacing: 12) {
                            SectionHeader(model.sortedIssues.count == 1 ? "Needs a fix" : "\(model.sortedIssues.count) things need a fix")
                            ForEach(model.sortedIssues) { i in
                                IssueCard(issue: i, titles: model.titles(of: i), model: model) { sheet = .issue(i.id) }
                            }
                        }
                    }
                    VStack(alignment: .leading, spacing: 12) {
                        SectionHeader("The river")
                        River(model: model) { sheet = $0 }
                    }
                    if !m.history.isEmpty {
                        VStack(alignment: .leading, spacing: 12) {
                            SectionHeader("Last 24 hours")
                            HealthRibbon(history: m.history, steps: model.steps)
                        }
                    }
                    NavigationLink { PipelineView() } label: {
                        InfoRow("list.bullet.rectangle", "Requests, coming up and recently added", nil, chevron: true)
                            .card(padding: 14)
                    }
                    .buttonStyle(.plain)
                } else if let e = model.error {
                    ContentUnavailableView("Couldn't read the pipeline", systemImage: "point.topleft.down.to.point.bottomright.curvepath",
                                           description: Text(e + " Pull to try again."))
                        .padding(.top, 80)
                } else {
                    PipelineSkeleton()
                }
            }
            .screen()
        }
        .scrollContentBackground(.hidden).background(Backdrop())
        .refreshable { await model.load() }
        .overlay(alignment: .bottom) { PipeToastView(toast: model.toast) }
        .sheet(item: $sheet) { s in
            NavigationStack {
                switch s {
                case .step(let id): StepSheet(id: id, model: model) { sheet = $0 }
                case .issue(let id): IssueSheet(id: id, model: model) { sheet = $0 }
                case .title(let key): TitleSheet(key: key, model: model)
                }
            }
            .presentationDetents([.medium, .large])
            .presentationDragIndicator(.visible)
            .presentationBackground(.regularMaterial)
            .presentationCornerRadius(28)
        }
    }
}

// MARK: - Pulse header: one glance says if films are getting through

private struct PulseHeader: View {
    let map: PipelineMap
    let checking: Bool
    let recheck: () -> Void
    @Environment(\.accessibilityReduceMotion) private var still

    private var tint: Color { PipeLook.color(map.status) }
    private var allClear: Bool { map.status == "ok" || map.status == nil && map.issues.isEmpty }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(alignment: .center, spacing: 16) {
                PipeOrb(symbol: allClear ? "checkmark" : (map.status == "stuck" ? "exclamationmark" : "waveform.path"),
                    color: tint, pulsing: map.status == "stuck", size: 58)
                VStack(alignment: .leading, spacing: 4) {
                    Text(map.headline ?? (allClear ? "Everything's flowing" : PipeLook.word(map.status)))
                        .font(.title3.weight(.bold)).foregroundStyle(.white)
                        .fixedSize(horizontal: false, vertical: true)
                    if let when = PipeLook.ago(map.checkedAt ?? map.at) {
                        Text("Checked \(when)").font(.caption).foregroundStyle(.white.opacity(0.7))
                    }
                }
                Spacer(minLength: 0)
            }
            HStack(spacing: 10) {
                stat(map.counts?.moving ?? sum(\.moving), "moving", Theme.accent)
                stat(map.counts?.stuck ?? map.titles.filter { $0.status == "stuck" }.count, "stuck", Theme.crit)
                stat(map.counts?.done24h ?? sum(\.done24h), "done today", .white)
                Spacer(minLength: 0)
                Button(action: recheck) {
                    Label("Check now", systemImage: "arrow.clockwise")
                        .font(.subheadline.weight(.semibold))
                        .symbolEffect(.rotate, isActive: checking)
                        .padding(.horizontal, 14).frame(minHeight: 38)
                        .background(.white.opacity(0.16), in: Capsule())
                        .foregroundStyle(.white)
                }
                .buttonStyle(.plain).disabled(checking)
                .accessibilityHint("Reads the seedbox, SeedSync, Radarr, Sonarr and Plex again now")
            }
        }
        .padding(20)
        .background { GlowField(tint: tint, still: still).clipShape(RoundedRectangle(cornerRadius: 26, style: .continuous)) }
        .overlay(RoundedRectangle(cornerRadius: 26, style: .continuous).strokeBorder(.white.opacity(0.12)))
        .padding(.top, 8)
        .sensoryFeedback(.warning, trigger: map.status) { _, new in new == "stuck" }
    }

    private func sum(_ k: KeyPath<PipelineStep.Counts, Int?>) -> Int {
        map.steps.compactMap { $0.counts?[keyPath: k] }.reduce(0, +)
    }

    private func stat(_ n: Int, _ label: String, _ color: Color) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("\(n)").font(.title2.weight(.bold).monospacedDigit()).foregroundStyle(n > 0 ? color : .white.opacity(0.5))
                .contentTransition(.numericText(value: Double(n)))
            Text(label).font(.caption2.weight(.medium)).foregroundStyle(.white.opacity(0.7))
        }
        .padding(.trailing, 6)
        .accessibilityElement(children: .combine)
    }
}

/// A slowly drifting mesh of the status colour over a deep background: calm teal when it flows, red when it doesn't.
private struct GlowField: View {
    let tint: Color
    let still: Bool
    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 20, paused: still)) { tl in
            let t = still ? 0 : tl.date.timeIntervalSinceReferenceDate
            let a = Float(sin(t * 0.35)) * 0.12, b = Float(cos(t * 0.27)) * 0.12
            let deep = Color(red: 0.03, green: 0.07, blue: 0.08)
            MeshGradient(width: 3, height: 3, points: [
                [0, 0], [0.5 + a, 0], [1, 0],
                [0, 0.5 + b], [0.5 - a, 0.5 + b], [1, 0.5 - a],
                [0, 1], [0.5 + b, 1], [1, 1],
            ], colors: [
                tint.opacity(0.85), deep, deep,
                deep, tint.opacity(0.45), deep,
                deep, deep, tint.opacity(0.55),
            ])
        }
    }
}

/// A glowing step or status ball. A stuck one breathes a ring outwards.
struct PipeOrb: View {
    let symbol: String
    let color: Color
    var pulsing = false
    var dim = false
    var size: CGFloat = 40
    @Environment(\.accessibilityReduceMotion) private var still
    @State private var beat = false

    var body: some View {
        ZStack {
            if pulsing && !still {
                Circle().stroke(color.opacity(0.6), lineWidth: 2)
                    .scaleEffect(beat ? 1.7 : 1).opacity(beat ? 0 : 0.9)
                    .animation(.easeOut(duration: 1.4).repeatForever(autoreverses: false), value: beat)
            }
            Circle()
                .fill(RadialGradient(colors: [color.opacity(dim ? 0.35 : 1), color.opacity(dim ? 0.15 : 0.55)],
                                     center: .topLeading, startRadius: 2, endRadius: size))
                .shadow(color: color.opacity(dim ? 0 : 0.55), radius: size / 4)
            Image(systemName: symbol)
                .font(.system(size: size * 0.42, weight: .bold))
                .foregroundStyle(.white.opacity(dim ? 0.6 : 1))
                .symbolEffect(.pulse, isActive: pulsing && !still)
        }
        .frame(width: size, height: size)
        .onAppear { beat = true }
        .accessibilityHidden(true)
    }
}

// MARK: - Where's my film?

private struct WhereIsIt: View {
    @Binding var query: String
    let titles: [PipelineTitle]
    let open: (PipelineTitle) -> Void

    private var found: [PipelineTitle] {
        let q = query.trimmingCharacters(in: .whitespaces)
        guard q.count >= 2 else { return [] }
        return Array(titles.filter { $0.name.localizedCaseInsensitiveContains(q) }.prefix(6))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 10) {
                Image(systemName: "sparkle.magnifyingglass").foregroundStyle(Theme.accent)
                TextField("Where's my film or show?", text: $query)
                    .textInputAutocapitalization(.words).autocorrectionDisabled().submitLabel(.search)
                    .onSubmit { if let first = found.first { open(first) } }
                if !query.isEmpty {
                    Button { query = "" } label: { Image(systemName: "xmark.circle.fill").foregroundStyle(Theme.dim) }
                        .buttonStyle(.plain).accessibilityLabel("Clear")
                }
            }
            .padding(.horizontal, 14).frame(minHeight: 48)
            .background(Theme.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))

            if query.count >= 2 {
                if found.isEmpty {
                    Text("Nothing called that is on its way. If it's already on Plex, it's done.")
                        .font(.caption).foregroundStyle(Theme.dim).padding(.horizontal, 6)
                } else {
                    VStack(spacing: 0) {
                        ForEach(found) { t in
                            Button { open(t) } label: { PipeTitleRow(title: t, showStep: true) }.buttonStyle(.plain)
                            if t.id != found.last?.id { Divider().overlay(Theme.line) }
                        }
                    }
                    .card(padding: 10)
                    .transition(.opacity.combined(with: .move(edge: .top)))
                }
            }
        }
        .animation(.smooth, value: found.map(\.key))
    }
}

// MARK: - Problem cards: the fix is one tap away

private struct IssueCard: View {
    let issue: PipelineIssue
    let titles: [PipelineTitle]
    let model: PipelineModel
    let open: () -> Void

    private var tint: Color { PipeLook.color(issue.severity ?? issue.status) }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Button(action: open) {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 8) {
                        Image(systemName: PipeLook.icon(issue.step)).foregroundStyle(tint)
                        Text(PipeLook.name(issue.step).uppercased()).font(.caption2.weight(.bold)).foregroundStyle(tint)
                            .tracking(0.6)
                        Spacer()
                        if let n = issue.count, n > 0 { Pill(text: n == 1 ? "1 title" : "\(n) titles", color: tint) }
                    }
                    Text(issue.title ?? "Something is stuck").font(.headline).foregroundStyle(Theme.fg)
                        .multilineTextAlignment(.leading)
                    if let why = issue.why {
                        Text(why).font(.subheadline).foregroundStyle(Theme.dim).multilineTextAlignment(.leading)
                            .lineLimit(3)
                    }
                    HStack(spacing: 10) {
                        if !titles.isEmpty { PosterStack(titles: titles, max: 6, size: 26) }
                        if let since = PipeLook.ago(issue.since) { Text("since \(since)").font(.caption).foregroundStyle(Theme.dim) }
                        Spacer()
                        Image(systemName: "chevron.right").font(.caption.weight(.semibold)).foregroundStyle(Theme.dim)
                    }
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)

            if let main = issue.fixes.first {
                HStack(spacing: 8) {
                    PipeFixButton(fix: main, issue: issue.id, title: nil, model: model, prominent: true)
                    if issue.fixes.count > 1 {
                        Menu {
                            ForEach(issue.fixes.dropFirst()) { f in
                                // One that asks first opens the problem, where its button shows what it would do.
                                Button(f.label ?? f.id) {
                                    if f.asksFirst { open() } else { Task { await model.run(f, issue: issue.id, title: nil) } }
                                }
                            }
                        } label: {
                            Image(systemName: "ellipsis").font(.headline).frame(width: 50, height: 50)
                                .background(Theme.card2, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                        }
                        .accessibilityLabel("More fixes")
                    }
                }
            }
        }
        .card()
        .overlay(alignment: .leading) {
            UnevenRoundedRectangle(topLeadingRadius: 20, bottomLeadingRadius: 20).fill(tint).frame(width: 4)
        }
        .shadow(color: tint.opacity(0.18), radius: 14, y: 4)
    }
}

/// Runs one fix. A safe fix runs on the tap and shows its steps as they happen. "asks" and "danger" fixes first
/// open a sheet with what the hub says they'd do (and the exact list for a danger fix), and wait for a yes.
struct PipeFixButton: View {
    let fix: PipelineFix
    let issue: String?
    let title: String?
    let model: PipelineModel
    var prominent = false
    @State private var busy = false
    @State private var done = false
    @State private var step: String?
    @State private var asking: PipelineFixReply?

    private var tint: Color { fix.risk == "danger" ? Theme.crit : Theme.accent }

    var body: some View {
        Button {
            Task {
                if fix.asksFirst {
                    busy = true
                    let p = await model.preview(fix, issue: issue, title: title)
                    busy = false
                    asking = p ?? PipelineFixReply.empty
                } else { await go(token: nil) }
            }
        } label: {
            HStack(spacing: 8) {
                if busy { ProgressView().tint(prominent ? Theme.onAccent : tint) }
                else if done { Image(systemName: "checkmark.circle.fill").transition(.scale.combined(with: .opacity)) }
                else { Image(systemName: fix.risk == "danger" ? "exclamationmark.triangle.fill" : "wand.and.stars") }
                VStack(alignment: .leading, spacing: 1) {
                    Text(done ? "Done" : (fix.label ?? "Fix it")).lineLimit(2).multilineTextAlignment(.leading)
                    if busy, let step { Text(step).font(.caption2).opacity(0.8).lineLimit(1) }
                }
                if fix.auto == true && !busy && !done {
                    Image(systemName: "bolt.badge.automatic.fill").font(.caption).opacity(0.7)
                        .accessibilityLabel("Runs by itself")
                }
            }
            .font(.subheadline.weight(.semibold))
            .frame(maxWidth: .infinity, minHeight: 50)
            .padding(.horizontal, 12)
            .foregroundStyle(prominent ? Theme.onAccent : tint)
            .background(prominent ? AnyShapeStyle(tint) : AnyShapeStyle(Theme.card2),
                        in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        }
        .buttonStyle(.plain)
        .disabled(busy)
        .sensoryFeedback(.success, trigger: done)
        .sheet(item: $asking) { p in
            FixPreviewSheet(fix: fix, reply: p) { token in
                asking = nil
                Task { await go(token: token) }
            }
            .presentationDetents([.medium, .large])
            .presentationDragIndicator(.visible)
        }
    }

    private func go(token: String?) async {
        busy = true; step = nil
        let ok = await model.run(fix, issue: issue, title: title, token: token) { r in
            if let last = r.steps.last?.text { withAnimation { step = last } }
        }
        busy = false
        if ok {
            withAnimation(.spring(duration: 0.35)) { done = true }
            try? await Task.sleep(for: .seconds(3))
            withAnimation { done = false }
        }
    }
}

extension PipelineFixReply: Identifiable {
    var id: String { (token ?? "") + (preview?.summary ?? "") + (message ?? "") }
    static var empty: PipelineFixReply { try! HubClient.decoder.decode(PipelineFixReply.self, from: Data("{}".utf8)) }
}

/// What a fix will do, before it does it: the hub's summary, the titles or torrents it touches, and a clear yes.
private struct FixPreviewSheet: View {
    let fix: PipelineFix
    let reply: PipelineFixReply
    let go: (String?) -> Void
    @Environment(\.dismiss) private var dismiss

    private var danger: Bool { fix.risk == "danger" }

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    HStack(spacing: 12) {
                        PipeOrb(symbol: danger ? "exclamationmark.triangle.fill" : "wand.and.stars",
                                color: danger ? Theme.crit : Theme.accent, size: 46)
                        Text(fix.label ?? "Fix it").font(.title3.weight(.bold))
                    }
                    if reply.preview?.nothing == true {
                        Label("Nothing to do right now. It's already fine.", systemImage: "checkmark.circle.fill")
                            .foregroundStyle(Theme.accent)
                    } else {
                        if let sum = reply.preview?.summary ?? reply.message { Text(sum).font(.body) }
                        HStack(spacing: 8) {
                            if let n = reply.preview?.count, n > 0 { Pill(text: "\(n) items", color: danger ? Theme.crit : Theme.accent) }
                            if let b = PipeLook.bytes(reply.preview?.bytes) { Pill(text: b, color: Theme.dim) }
                        }
                        if let items = reply.preview?.items, !items.isEmpty {
                            VStack(alignment: .leading, spacing: 0) {
                                ForEach(Array(items.prefix(60).enumerated()), id: \.offset) { _, it in
                                    HStack {
                                        Text(it.name ?? "").font(.subheadline).lineLimit(1)
                                        Spacer()
                                        if let d = it.detail { Text(d).font(.caption).foregroundStyle(Theme.dim).lineLimit(1) }
                                    }
                                    .padding(.vertical, 7)
                                    Divider().overlay(Theme.line)
                                }
                                if items.count > 60 {
                                    Text("and \(items.count - 60) more").font(.caption).foregroundStyle(Theme.dim).padding(.top, 6)
                                }
                            }
                            .card(padding: 12)
                        }
                        if let c = reply.confirm ?? fix.confirm {
                            Text(c).font(.subheadline.weight(.medium)).foregroundStyle(danger ? Theme.crit : Theme.fg)
                        }
                    }
                }
                .padding(20)
            }
            .safeAreaInset(edge: .bottom) {
                if reply.preview?.nothing != true {
                    PrimaryButton(title: danger ? "Do it" : "Go ahead",
                                  symbol: danger ? "exclamationmark.triangle.fill" : "checkmark",
                                  color: danger ? Theme.crit : Theme.accent) { go(reply.token) }
                        .padding(.horizontal, 20).padding(.bottom, 8)
                        .background(.bar)
                }
            }
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Not now") { dismiss() } } }
            .navigationBarTitleDisplayMode(.inline)
        }
    }
}

// MARK: - The river

private struct River: View {
    let model: PipelineModel
    let open: (PipeSheet) -> Void

    var body: some View {
        let steps = model.steps
        VStack(spacing: 0) {
            ForEach(Array(steps.enumerated()), id: \.element.id) { i, s in
                Button { open(.step(s.id)) } label: {
                    StepRow(step: s, above: i > 0 ? steps[i - 1] : nil, last: i == steps.count - 1,
                            titles: model.titles(at: s.id)) { open(.title($0.key)) }
                }
                .buttonStyle(.plain)
            }
        }
        .padding(.vertical, 6)
    }
}

/// One step: the river's line on the left with titles flowing down it, the step's ball, and its card.
private struct StepRow: View {
    let step: PipelineStep
    let above: PipelineStep?
    let last: Bool
    let titles: [PipelineTitle]
    let openTitle: (PipelineTitle) -> Void

    private let gutter: CGFloat = 52
    private var tint: Color { PipeLook.color(step.status) }
    private var quiet: Bool { step.status == "off" || step.status == "unknown" }

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            ZStack(alignment: .top) {
                VStack(spacing: 0) {
                    // The stretch coming in carries the step above's flow; the stretch going out carries this one's.
                    FlowLine(status: above.map { Self.out($0) } ?? "none", moving: above?.counts?.moving ?? 0)
                        .frame(height: 22)
                    Color.clear.frame(height: 44)
                    FlowLine(status: last ? "none" : Self.out(step), moving: step.counts?.moving ?? 0)
                }
                PipeOrb(symbol: PipeLook.icon(step.id), color: tint, pulsing: step.status == "stuck", dim: quiet, size: 44)
                    .padding(.top, 22)
            }
            .frame(width: gutter)
            .frame(maxHeight: .infinity, alignment: .top)

            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .firstTextBaseline) {
                    Text(step.name ?? PipeLook.name(step.id)).font(.headline).foregroundStyle(Theme.fg)
                    Spacer()
                    PipeStatusPill(status: step.status)
                }
                if let h = step.headline {
                    Text(h).font(.subheadline).foregroundStyle(step.status == "stuck" ? Theme.fg : Theme.dim)
                        .fixedSize(horizontal: false, vertical: true)
                }
                if let f = step.meter?.fraction {
                    MeterLine(meter: step.meter!, fraction: f)
                }
                HStack(spacing: 12) {
                    if !titles.isEmpty { PosterStack(titles: titles, max: 7, size: 28, tap: openTitle) }
                    Spacer(minLength: 0)
                    counts
                }
            }
            .padding(14)
            .background(Theme.card.opacity(quiet ? 0.6 : 1), in: RoundedRectangle(cornerRadius: 18, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous)
                .strokeBorder(step.status == "stuck" ? Theme.crit.opacity(0.5) : (quiet ? Theme.line : .clear),
                              style: StrokeStyle(lineWidth: 1, dash: step.status == "unknown" ? [5, 4] : [])))
            .padding(.top, 14).padding(.bottom, 6)
        }
        .fixedSize(horizontal: false, vertical: true)   // the river's line runs the full height of the card
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(step.name ?? PipeLook.name(step.id)), \(PipeLook.word(step.status)). \(step.headline ?? "")")
        .accessibilityHint("Shows why and how to fix it")
    }

    @ViewBuilder private var counts: some View {
        HStack(spacing: 10) {
            if let r = step.rate?.bytesPerS, r > 0, let s = PipeLook.bytes(r) {
                Label(s + "/s", systemImage: "speedometer").labelStyle(.titleAndIcon)
            }
            if let w = step.counts?.waiting, w > 0 { Label("\(w)", systemImage: "hourglass") }
            if let m = step.counts?.moving, m > 0 { Label("\(m)", systemImage: "arrow.down") }
            if let d = step.counts?.done24h, d > 0 { Label("\(d)", systemImage: "checkmark") }
        }
        .font(.caption.weight(.semibold).monospacedDigit())
        .foregroundStyle(Theme.dim)
    }

    /// How the river leaves a step: it stops at a stuck or off step, slows at a slow one.
    static func out(_ s: PipelineStep) -> String { s.status }
}

/// A stretch of river. Flowing: lit dots run down it, more when more is moving. Slow: fewer and slower, amber.
/// Stuck, off or can't see: the line goes dim and dashed and nothing moves, so the break is visible at a glance.
private struct FlowLine: View {
    let status: String
    let moving: Int
    @Environment(\.accessibilityReduceMotion) private var still

    var body: some View {
        let color = PipeLook.color(status)
        let flows = status == "ok" || status == "slow"
        TimelineView(.animation(minimumInterval: 1 / 30, paused: still || !flows)) { tl in
            Canvas { ctx, size in
                let x = size.width / 2
                var line = Path(); line.move(to: CGPoint(x: x, y: 0)); line.addLine(to: CGPoint(x: x, y: size.height))
                guard status != "none" else { return }
                if flows {
                    ctx.stroke(line, with: .color(color.opacity(0.28)), lineWidth: 3)
                    guard !still else { return }
                    let speed: Double = status == "slow" ? 14 : 38          // points a second
                    let gap: Double = moving > 6 ? 14 : moving > 0 ? 22 : 40
                    let t = tl.date.timeIntervalSinceReferenceDate * speed
                    var y = t.truncatingRemainder(dividingBy: gap) - gap
                    while y < size.height {
                        if y > -4 {
                            let r: CGFloat = moving > 0 ? 3 : 2
                            let dot = Path(ellipseIn: CGRect(x: x - r, y: y - r, width: r * 2, height: r * 2))
                            ctx.fill(dot, with: .color(color.opacity(moving > 0 ? 0.95 : 0.5)))
                        }
                        y += gap
                    }
                } else {
                    ctx.stroke(line, with: .color(color.opacity(status == "stuck" ? 0.25 : 0.2)),
                               style: StrokeStyle(lineWidth: 2, lineCap: .round, dash: [3, 6]))
                }
            }
        }
        .accessibilityHidden(true)
    }
}

private struct PipeStatusPill: View {
    let status: String
    var body: some View {
        HStack(spacing: 5) {
            Circle().fill(PipeLook.color(status)).frame(width: 7, height: 7)
            Text(PipeLook.word(status))
        }
        .font(.caption.weight(.semibold))
        .padding(.horizontal, 9).padding(.vertical, 4)
        .foregroundStyle(PipeLook.color(status))
        .background(PipeLook.color(status).opacity(0.14), in: Capsule())
        .overlay(Capsule().strokeBorder(PipeLook.color(status).opacity(status == "unknown" ? 0.5 : 0),
                                        style: StrokeStyle(lineWidth: 1, dash: [3, 3])))
    }
}

private struct MeterLine: View {
    let meter: PipelineStep.Meter
    let fraction: Double
    var body: some View {
        let color = fraction >= 0.97 ? Theme.crit : fraction >= 0.85 ? Theme.warn : Theme.accent
        VStack(alignment: .leading, spacing: 4) {
            ProgressBar(value: fraction, color: color)
            if let u = meter.used, let t = meter.total {
                Text("\(Int(u).formatted()) of \(Int(t).formatted()) \(meter.unit ?? "") used")
                    .font(.caption2.monospacedDigit()).foregroundStyle(Theme.dim)
            }
        }
    }
}

/// Overlapping poster dots for the titles at a step; a stuck one has a red ring.
private struct PosterStack: View {
    let titles: [PipelineTitle]
    var max: Int = 6
    var size: CGFloat = 28
    var tap: ((PipelineTitle) -> Void)?

    var body: some View {
        HStack(spacing: -size * 0.3) {
            ForEach(titles.prefix(max)) { t in
                PosterDot(title: t, size: size)
                    .onTapGesture { tap?(t) }
            }
            if titles.count > max {
                Text("+\(titles.count - max)").font(.caption2.weight(.bold)).foregroundStyle(Theme.dim)
                    .frame(width: size, height: size).background(Theme.card2, in: Circle())
                    .overlay(Circle().strokeBorder(Theme.card, lineWidth: 2))
            }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(titles.prefix(4).map(\.name).joined(separator: ", ") + (titles.count > 4 ? " and \(titles.count - 4) more" : ""))
    }
}

private struct PosterDot: View {
    let title: PipelineTitle
    var size: CGFloat = 28
    var body: some View {
        HubImage(path: title.poster) {
            Theme.card2.overlay(Text(String(title.name.prefix(1))).font(.caption2.weight(.bold)).foregroundStyle(Theme.dim))
        }
        .frame(width: size, height: size)
        .clipShape(Circle())
        .overlay(Circle().strokeBorder(title.status == "stuck" ? Theme.crit : Theme.card, lineWidth: title.status == "stuck" ? 2.5 : 2))
    }
}

// MARK: - Last 24 hours, one ribbon per step

private struct HealthRibbon: View {
    let history: [PipelineHistoryPoint]
    let steps: [PipelineStep]

    var body: some View {
        let points = history.sorted { $0.at < $1.at }
        VStack(alignment: .leading, spacing: 8) {
            ForEach(steps) { s in
                HStack(spacing: 10) {
                    Text(s.name ?? PipeLook.name(s.id)).font(.caption).foregroundStyle(Theme.dim)
                        .frame(width: 104, alignment: .leading).lineLimit(1)
                    Canvas { ctx, size in
                        guard !points.isEmpty else { return }
                        let w = size.width / CGFloat(points.count)
                        for (i, p) in points.enumerated() {
                            let st = p.steps[s.id]
                            let r = CGRect(x: CGFloat(i) * w, y: 0, width: max(w - 0.6, 0.6), height: size.height)
                            ctx.fill(Path(r), with: .color(st == nil ? Theme.line : PipeLook.color(st).opacity(st == "ok" ? 0.55 : 0.95)))
                        }
                    }
                    .frame(height: 12)
                    .clipShape(Capsule())
                }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(summary(s, points))
            }
            HStack {
                if let first = points.first { Text(Date(timeIntervalSince1970: first.at).formatted(date: .omitted, time: .shortened)) }
                Spacer()
                Text("now")
            }
            .font(.caption2).foregroundStyle(Theme.dim).padding(.leading, 114)
        }
        .card()
    }

    private func summary(_ s: PipelineStep, _ points: [PipelineHistoryPoint]) -> String {
        let bad = points.filter { $0.steps[s.id] == "stuck" }.count
        let name = s.name ?? PipeLook.name(s.id)
        return bad == 0 ? "\(name): no stops in the last day" : "\(name): stuck in \(bad) of \(points.count) checks in the last day"
    }
}

// MARK: - Sheets

private struct StepSheet: View {
    let id: String
    let model: PipelineModel
    let open: (PipeSheet) -> Void

    var body: some View {
        if let s = model.step(id) {
            let titles = model.titles(at: id)
            let issues = s.issues.compactMap { model.issue($0) }
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    HStack(spacing: 14) {
                        PipeOrb(symbol: PipeLook.icon(s.id), color: PipeLook.color(s.status), pulsing: s.status == "stuck", size: 52)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(s.name ?? PipeLook.name(s.id)).font(.title2.weight(.bold))
                            PipeStatusPill(status: s.status)
                        }
                    }
                    if let h = s.headline { Text(h).font(.body) }
                    if let svc = s.service {
                        InfoRow(PipeLook.icon(s.id), color: PipeLook.color(svc.status), svc.name ?? svc.id ?? "Service",
                                [svc.status.map { PipeLook.word($0) }, svc.detail].compactMap { $0 }.joined(separator: " · "))
                            .card(padding: 12)
                    }
                    if let m = s.meter, let f = m.fraction { MeterLine(meter: m, fraction: f).card(padding: 14) }
                    tiles(s)
                    ForEach(issues) { i in
                        IssueCard(issue: i, titles: model.titles(of: i), model: model) { open(.issue(i.id)) }
                    }
                    if !titles.isEmpty {
                        VStack(alignment: .leading, spacing: 0) {
                            SectionHeader("Here now")
                            ForEach(titles) { t in
                                Button { open(.title(t.key)) } label: { PipeTitleRow(title: t, showStep: false) }.buttonStyle(.plain)
                                Divider().overlay(Theme.line)
                            }
                        }
                    } else if issues.isEmpty {
                        Text("Nothing is waiting here.").font(.subheadline).foregroundStyle(Theme.dim)
                    }
                    if let when = PipeLook.ago(s.checkedAt) {
                        Text("Checked \(when)").font(.caption).foregroundStyle(Theme.dim)
                    }
                }
                .padding(20)
            }
            .navigationBarTitleDisplayMode(.inline)
        } else {
            ContentUnavailableView("That step is gone", systemImage: "questionmark.circle")
        }
    }

    private func tiles(_ s: PipelineStep) -> some View {
        HStack(spacing: 10) {
            tile(s.counts?.waiting, "waiting", "hourglass")
            tile(s.counts?.moving, "moving", "arrow.down")
            tile(s.counts?.done24h, "done today", "checkmark")
            if let r = s.rate?.bytesPerS, let b = PipeLook.bytes(r) { tile(nil, b + "/s", "speedometer") }
        }
    }

    private func tile(_ n: Int?, _ label: String, _ icon: String) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Image(systemName: icon).foregroundStyle(Theme.accent)
            if let n { Text("\(n)").font(.title3.weight(.bold).monospacedDigit()) }
            Text(label).font(.caption2).foregroundStyle(Theme.dim)
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .card(padding: 12)
    }
}

private struct IssueSheet: View {
    let id: String
    let model: PipelineModel
    let open: (PipeSheet) -> Void

    var body: some View {
        if let i = model.issue(id) {
            let tint = PipeLook.color(i.severity ?? i.status)
            let titles = model.titles(of: i)
            ScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    HStack(spacing: 14) {
                        PipeOrb(symbol: PipeLook.icon(i.step), color: tint, pulsing: tint == Theme.crit, size: 52)
                        VStack(alignment: .leading, spacing: 4) {
                            Text(PipeLook.name(i.step)).font(.caption.weight(.bold)).foregroundStyle(tint)
                            Text(i.title ?? "Something is stuck").font(.title3.weight(.bold))
                        }
                    }
                    if let why = i.why { Text(why).font(.body) }
                    HStack(spacing: 8) {
                        if let n = i.count, n > 0 { Pill(text: n == 1 ? "1 title" : "\(n) titles", color: tint) }
                        if let s = PipeLook.ago(i.since) { Pill(text: "since \(s)", color: Theme.dim) }
                    }
                    if !i.fixes.isEmpty {
                        VStack(alignment: .leading, spacing: 10) {
                            SectionHeader("Fix it")
                            ForEach(Array(i.fixes.enumerated()), id: \.element.id) { n, f in
                                PipeFixButton(fix: f, issue: i.id, title: nil, model: model, prominent: n == 0)
                                if let c = f.confirm, !f.asksFirst { Text(c).font(.caption).foregroundStyle(Theme.dim) }
                            }
                        }
                    }
                    if !i.evidence.isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            SectionHeader("What the hub saw")
                            VStack(alignment: .leading, spacing: 4) {
                                ForEach(i.evidence, id: \.self) { Text($0).font(.caption.monospaced()).foregroundStyle(Theme.dim) }
                            }
                            .card(padding: 12, color: Theme.card2)
                        }
                    }
                    if !titles.isEmpty {
                        VStack(alignment: .leading, spacing: 0) {
                            SectionHeader("Held up")
                            ForEach(titles) { t in
                                Button { open(.title(t.key)) } label: { PipeTitleRow(title: t, showStep: true) }.buttonStyle(.plain)
                                Divider().overlay(Theme.line)
                            }
                        }
                    } else if !i.titles.isEmpty {
                        Text(i.titles.joined(separator: ", ")).font(.subheadline).foregroundStyle(Theme.dim)
                    }
                }
                .padding(20)
            }
            .navigationBarTitleDisplayMode(.inline)
        } else {
            ContentUnavailableView("Fixed", systemImage: "checkmark.circle.fill",
                                   description: Text("The hub doesn't see this problem any more."))
                .foregroundStyle(Theme.accent)
        }
    }
}

/// One title's road from asked for to ready to watch: the steps it passed, where it is now, what to do about it.
private struct TitleSheet: View {
    let key: String
    let model: PipelineModel
    @State private var journey: PipelineJourney?
    @State private var failed: String?
    @Environment(\.accessibilityReduceMotion) private var still

    private var row: PipelineTitle? { model.map?.titles.first { $0.key == key } }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 20) {
                header
                if let note = journey?.note ?? row?.note {
                    Text(note).font(.body).foregroundStyle(Theme.fg)
                }
                road
                let fixes = journey?.fixes ?? []
                let issueFixes = model.issue(row?.issue)?.fixes ?? []
                if !(fixes.isEmpty && issueFixes.isEmpty) {
                    VStack(alignment: .leading, spacing: 10) {
                        SectionHeader("Fix it")
                        ForEach(Array((fixes.isEmpty ? issueFixes : fixes).enumerated()), id: \.element.id) { n, f in
                            PipeFixButton(fix: f, issue: row?.issue, title: key, model: model, prominent: n == 0)
                        }
                    }
                }
                if let failed { Text(failed).font(.caption).foregroundStyle(Theme.dim) }
            }
            .padding(20)
        }
        .navigationBarTitleDisplayMode(.inline)
        .task(id: key) { await load() }
        .onReceive(NotificationCenter.default.publisher(for: .pipelineChanged)) { _ in Task { await load() } }
    }

    private func load() async {
        do {
            let leaf = "title/" + (key.addingPercentEncoding(withAllowedCharacters: .alphanumerics.union(.init(charactersIn: ":-_."))) ?? key)
            journey = try await HubClient.shared.get(model.path(leaf))
            failed = nil
        } catch { if journey == nil { failed = "The hub couldn't trace this title's journey yet." } }
    }

    private var header: some View {
        let poster = journey?.poster ?? row?.poster
        let name = journey?.name ?? row?.name ?? "Title"
        let year = journey?.year ?? row?.year
        let status = journey?.status ?? row?.status
        return HStack(alignment: .bottom, spacing: 16) {
            HubImage(path: poster) {
                Theme.card2.overlay(Image(systemName: (journey?.kind ?? row?.kind) == "series" ? "tv" : "film").font(.title).foregroundStyle(Theme.dim))
            }
            .frame(width: 96, height: 144)
            .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
            .shadow(color: .black.opacity(0.35), radius: 12, y: 6)
            VStack(alignment: .leading, spacing: 6) {
                Text(name).font(.title2.weight(.bold)).fixedSize(horizontal: false, vertical: true)
                Text([year.map { String($0) }, row?.detail, (journey?.kind ?? row?.kind).map { $0 == "series" ? "Series" : "Film" }]
                    .compactMap { $0 }.joined(separator: " · "))
                    .font(.subheadline).foregroundStyle(Theme.dim)
                HStack(spacing: 6) {
                    Circle().fill(PipeLook.color(status)).frame(width: 8, height: 8)
                    Text(PipeLook.titleWord(status) + " · " + PipeLook.name(journey?.step ?? row?.step))
                }
                .font(.caption.weight(.semibold)).foregroundStyle(PipeLook.color(status))
                if let who = row?.requestedBy { Text("Asked for by \(who)").font(.caption).foregroundStyle(Theme.dim) }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(16)
        .background {
            HubImage(path: poster) { Theme.card2 }
                .blur(radius: 40).opacity(0.5)
                .clipShape(RoundedRectangle(cornerRadius: 24, style: .continuous))
        }
    }

    /// All seven steps, top to bottom: done ones ticked with when, the current one lit, the rest waiting.
    private var road: some View {
        let legs = journey?.journey ?? []
        let current = journey?.step ?? row?.step
        let currentIndex = PipeLook.order.firstIndex(of: current ?? "") ?? -1
        let status = journey?.status ?? row?.status
        return VStack(alignment: .leading, spacing: 0) {
            ForEach(Array(PipeLook.order.enumerated()), id: \.element) { i, step in
                let leg = legs.last { $0.step == step }
                let isNow = step == current && status != "done"
                let passed = i < currentIndex || (step == current && status == "done") || (leg != nil && !isNow && i <= currentIndex)
                let tint = isNow ? PipeLook.color(status) : passed ? Theme.accent : Theme.dim
                HStack(alignment: .top, spacing: 14) {
                    VStack(spacing: 0) {
                        ZStack {
                            Circle().fill(passed || isNow ? tint : .clear).frame(width: 22, height: 22)
                            Circle().strokeBorder(tint, lineWidth: 2).frame(width: 22, height: 22)
                            if passed { Image(systemName: "checkmark").font(.caption2.weight(.heavy)).foregroundStyle(.white) }
                            if isNow && status == "stuck" { Image(systemName: "exclamationmark").font(.caption2.weight(.heavy)).foregroundStyle(.white) }
                        }
                        .scaleEffect(isNow && !still ? 1.12 : 1)
                        if i < PipeLook.order.count - 1 {
                            Rectangle().fill(passed ? Theme.accent : Theme.line).frame(width: 2).frame(minHeight: 26)
                        }
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text(model.step(step)?.name ?? PipeLook.name(step))
                            .font(.subheadline.weight(isNow ? .bold : .medium))
                            .foregroundStyle(passed || isNow ? Theme.fg : Theme.dim)
                        if isNow, let p = row?.progress, p > 0, p < 1 {
                            ProgressBar(value: p, color: tint).frame(maxWidth: 220)
                            Text([Int(p * 100).formatted() + "%", PipeLook.eta(row?.etaS), PipeLook.bytes(row?.sizeBytes)]
                                .compactMap { $0 }.joined(separator: " · "))
                                .font(.caption2.monospacedDigit()).foregroundStyle(Theme.dim)
                        }
                        if let note = leg?.note { Text(note).font(.caption).foregroundStyle(Theme.dim) }
                        if let when = PipeLook.ago(leg?.at) { Text(when).font(.caption2).foregroundStyle(Theme.dim) }
                    }
                    .padding(.bottom, 14)
                    Spacer(minLength: 0)
                }
                .accessibilityElement(children: .combine)
            }
        }
        .card()
    }
}

// MARK: - Small shared pieces

private struct PipeTitleRow: View {
    let title: PipelineTitle
    let showStep: Bool
    var body: some View {
        HStack(spacing: 12) {
            HubImage(path: title.poster) {
                Theme.card2.overlay(Image(systemName: title.kind == "series" ? "tv" : "film").foregroundStyle(Theme.dim))
            }
            .frame(width: 38, height: 56).clipShape(RoundedRectangle(cornerRadius: 6))
            VStack(alignment: .leading, spacing: 3) {
                Text(title.name + (title.year.map { " (\($0))" } ?? "")).font(.subheadline.weight(.semibold)).lineLimit(1)
                Text([showStep ? PipeLook.name(title.step) : nil, title.note ?? title.detail].compactMap { $0 }.joined(separator: " · "))
                    .font(.caption).foregroundStyle(title.status == "stuck" ? Theme.crit : Theme.dim).lineLimit(2)
                if let p = title.progress, p > 0, p < 1 {
                    ProgressBar(value: p, color: PipeLook.color(title.status)).frame(maxWidth: 180)
                }
            }
            Spacer(minLength: 4)
            VStack(alignment: .trailing, spacing: 2) {
                Text(PipeLook.titleWord(title.status)).font(.caption2.weight(.bold)).foregroundStyle(PipeLook.color(title.status))
                if let e = PipeLook.eta(title.etaS) { Text(e).font(.caption2).foregroundStyle(Theme.dim) }
            }
        }
        .padding(.vertical, 8)
        .contentShape(Rectangle())
    }
}

private struct PipeToastView: View {
    let toast: PipelineModel.Toast?
    var body: some View {
        if let toast {
            HStack(spacing: 10) {
                Image(systemName: toast.ok ? "checkmark.circle.fill" : "exclamationmark.triangle.fill")
                    .foregroundStyle(toast.ok ? Theme.accent : Theme.warn)
                Text(toast.text).font(.subheadline.weight(.medium)).lineLimit(3)
            }
            .padding(.horizontal, 18).padding(.vertical, 14)
            .background(.thickMaterial, in: Capsule())
            .shadow(color: .black.opacity(0.2), radius: 16, y: 6)
            .padding(.bottom, 24).padding(.horizontal, 20)
            .transition(.move(edge: .bottom).combined(with: .opacity))
            .id(toast.id)
            .accessibilityAddTraits(.updatesFrequently)
        }
    }
}

/// While the first map loads: the river's shape, softly shimmering, so the screen is never blank.
private struct PipelineSkeleton: View {
    @State private var on = false
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            RoundedRectangle(cornerRadius: 26).fill(Theme.card).frame(height: 150)
            ForEach(PipeLook.order, id: \.self) { s in
                HStack(spacing: 12) {
                    PipeOrb(symbol: PipeLook.icon(s), color: Theme.dim, dim: true, size: 40)
                    VStack(alignment: .leading, spacing: 6) {
                        Text(PipeLook.name(s)).font(.headline).foregroundStyle(Theme.dim)
                        RoundedRectangle(cornerRadius: 4).fill(Theme.card2).frame(width: 160, height: 10)
                    }
                    Spacer()
                }
                .padding(12).background(Theme.card, in: RoundedRectangle(cornerRadius: 18))
            }
        }
        .padding(.top, 8)
        .opacity(on ? 0.55 : 1)
        .animation(.easeInOut(duration: 0.9).repeatForever(), value: on)
        .onAppear { on = true }
        .accessibilityLabel("Reading the pipeline")
    }
}

#if DEBUG
#Preview("Stuck at the seedbox") {
    let json = """
    {"status": "stuck", "headline": "127 downloads stopped: the seedbox is full", "checked_at": \(Date().timeIntervalSince1970 - 40),
     "counts": {"moving": 3, "stuck": 127, "done_24h": 12},
     "steps": [
      {"id": "ask", "name": "Asked for", "status": "ok", "headline": "2 new asks today", "counts": {"waiting": 2, "done_24h": 4}},
      {"id": "find", "name": "Finding a copy", "status": "ok", "headline": "Prowlarr found copies for everything asked", "counts": {"moving": 1}},
      {"id": "fetch", "name": "Downloading", "status": "stuck", "headline": "Seedbox full (1,770 of 1,770 GB)",
       "counts": {"waiting": 127, "moving": 3}, "meter": {"used": 1770, "total": 1770, "unit": "GB"}, "issues": ["seedbox-quota"]},
      {"id": "bring", "name": "Coming home", "status": "slow", "headline": "SeedSync copies one at a time", "rate": {"bytes_per_s": 25000000},
       "counts": {"moving": 1, "waiting": 29}, "issues": ["bring-serial"]},
      {"id": "file", "name": "Filing it", "status": "ok", "counts": {"done_24h": 6}},
      {"id": "library", "name": "On Plex", "status": "ok", "headline": "Plex scanned 4 min ago"},
      {"id": "watch", "name": "Ready to watch", "status": "unknown", "headline": "The hub can't read the catalog yet"}
     ],
     "issues": [
      {"id": "seedbox-quota", "step": "fetch", "severity": "bad", "title": "The seedbox is full",
       "why": "Finished torrents are never removed, so new ones stop with Quota exceeded.", "count": 127,
       "since": \(Date().timeIntervalSince1970 - 10800), "title_keys": ["radarr:1", "radarr:2"],
       "fixes": [{"id": "seedbox_cleanup", "label": "Remove finished torrents already on Plex", "risk": "asks",
                  "confirm": "Removes 140 torrents (819 GB) already home and imported."}, {"id": "recheck", "label": "Check again", "risk": "safe"}]},
      {"id": "bring-serial", "step": "bring", "severity": "warn", "title": "SeedSync copies one film at a time",
       "why": "29 finished films wait behind one transfer.", "count": 29,
       "fixes": [{"id": "seedsync_parallel", "label": "Copy 4 at once", "risk": "safe"}]}
     ],
     "titles": [
      {"key": "radarr:1", "name": "Wicker", "year": 2026, "kind": "movie", "step": "fetch", "status": "stuck", "note": "Quota exceeded", "issue": "seedbox-quota"},
      {"key": "radarr:2", "name": "The Odyssey", "year": 2026, "kind": "movie", "step": "fetch", "status": "stuck", "note": "Quota exceeded", "issue": "seedbox-quota"},
      {"key": "radarr:3", "name": "Paddington in Peru", "kind": "movie", "step": "bring", "status": "moving", "progress": 0.62, "eta_s": 540}
     ],
     "history": []}
    """
    let d = JSONDecoder(); d.keyDecodingStrategy = .convertFromSnakeCase
    let map = try! d.decode(PipelineMap.self, from: Data(json.utf8))
    return NavigationStack { PipelineMapScreen(model: PipelineModel(preview: map)) }
}
#endif
