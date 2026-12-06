import SwiftUI

/// The Christmas tree's lights. The hub sends the menu (quick buttons, vibes, colors, effects, palettes, presets)
/// and the tree as it is now; this screen draws it and sends back ids. Every change answers with the new tree.
enum TreeAPI {
    private static let hub = HubClient.shared

    static func tree() async throws -> TreeLights { try await hub.get("/v1/tree") }
    static func send(_ path: String, _ body: [String: Any] = [:]) async throws -> TreeLights {
        try await hub.post("/v1/tree/\(path)", body)
    }
    static func delete(preset id: Int) async throws -> TreeLights {
        try await hub.call("DELETE", "/v1/tree/presets/\(id)")
    }
}

@MainActor
final class TreeModel: ObservableObject {
    static let shared = TreeModel()

    @Published var tree: TreeLights? = HubClient.saved("/v1/tree")
    @Published var error: String?
    @Published var busy = false
    /// Which strand a vibe, color or effect goes to: "all" or an output id.
    @Published var target = "all"

    private var poller: Task<Void, Never>?

    func start() {
        guard poller == nil else { return }
        poller = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refresh()
                try? await Task.sleep(for: .seconds(6))
            }
        }
    }

    func stop() { poller?.cancel(); poller = nil }

    func refresh() async {
        guard !busy else { return }
        do {
            let t = try await TreeAPI.tree()
            if t != tree { tree = t }
            error = nil
        } catch {
            self.error = error.localizedDescription
        }
    }

    /// Body fields that go to the picked strand.
    func aim(_ body: [String: Any]) -> [String: Any] {
        target == "all" ? body : body.merging(["output": target]) { $1 }
    }

    func run(_ toast: String? = nil, _ op: @escaping () async throws -> TreeLights) {
        Task {
            busy = true; defer { busy = false }
            do {
                let t = try await op()
                tree = t; error = nil
                if t.dryRun == true { HomeStore.shared.show(t.message ?? "Practice mode: the tree was not changed") }
                else if let toast { HomeStore.shared.show(toast) }
            } catch HubClient.HubError.forbidden(let ask, let message) {
                if ask { HomeStore.shared.askParent = .init(what: message ?? "Can I change the tree lights?") }
                else { HomeStore.shared.show(message ?? "Not allowed", isError: true) }
            } catch {
                self.error = error.localizedDescription
                HomeStore.shared.show(error.localizedDescription, isError: true)
            }
        }
    }

    /// The strand the effect controls show (the first one when both are picked).
    var shown: TreeLights.Output? {
        tree?.outputs.first { $0.id == target } ?? tree?.outputs.first
    }
}

struct TreeView: View {
    @StateObject private var model = TreeModel.shared
    @State private var bri: Double = 50
    @State private var editingBri = false
    @State private var speed: Double = 50
    @State private var size: Double = 50
    @State private var custom: Color = .red
    @State private var naming = false
    @State private var presetName = ""

    var body: some View {
        ScrollView {
            VStack(spacing: 16) {
                if let t = model.tree {
                    TreeHeader(tree: t)
                    if let e = model.error { OfflineBanner(text: e) }
                    if let note = t.note { Label(note, systemImage: "music.note").font(.footnote).lightsCard() }
                    power(t)
                    quick(t)
                    if t.outputs.count > 1 { targetPicker(t) }
                    vibes(t)
                    colors(t)
                    effects(t)
                    presets(t)
                    strands(t)
                } else if let e = model.error {
                    OfflineBanner(text: e)
                } else {
                    ProgressView().tint(.white).frame(maxWidth: .infinity, minHeight: 300)
                }
            }
            // Room under the last row for the floating mic button.
            .padding(.horizontal, 16).padding(.bottom, 110)
        }
        .background(LightsBackdrop())
        .environment(\.colorScheme, .dark)
        .toolbarColorScheme(.dark, for: .navigationBar)
        // The tree has its own animation and the sliders sit where the cats walk.
        .catsStayAway()
        .navigationTitle(model.tree?.name ?? "Christmas tree").navigationBarTitleDisplayMode(.inline)
        .refreshable { await model.refresh() }
        .onAppear { model.target = "all"; model.start(); sync() }
        .onDisappear { model.stop() }
        .onChange(of: model.tree) { _, _ in sync() }
        .onChange(of: model.target) { _, _ in sync() }
        .alert("Save this look", isPresented: $naming) {
            TextField("Name", text: $presetName)
            Button("Save") {
                let name = presetName.trimmingCharacters(in: .whitespaces)
                guard !name.isEmpty else { return }
                model.run("Saved \(name)") { try await TreeAPI.send("presets", ["name": name]) }
            }
            Button("Cancel", role: .cancel) {}
        } message: { Text("It goes on the tree's controller, so it's there for everyone.") }
    }

    private func sync() {
        guard let t = model.tree else { return }
        if !editingBri, let b = t.brightness { bri = Double(b) }
        if let o = model.shown {
            speed = Double(o.speed ?? 50); size = Double(o.size ?? 50)
        }
    }

    // MARK: power and brightness

    private func power(_ t: TreeLights) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(t.on ? (t.summary ?? "On") : "Off").font(.title3.weight(.semibold))
                    Text(t.on ? "\(t.brightness ?? 0)% bright" : "Tap to light it up").font(.subheadline).foregroundStyle(.secondary)
                }
                Spacer()
                Toggle("Tree", isOn: Binding(get: { t.on }, set: { on in
                    model.run(on ? "Tree on" : "Tree off") { try await TreeAPI.send("power", ["on": on]) }
                }))
                .labelsHidden().tint(.green)
            }
            HStack(spacing: 10) {
                Image(systemName: "sun.min").foregroundStyle(.secondary)
                Slider(value: $bri, in: 1...100) { editing in
                    editingBri = editing
                    if !editing { model.run { try await TreeAPI.send("brightness", ["percent": Int(bri)]) } }
                }
                .tint(.yellow)
                Image(systemName: "sun.max.fill").foregroundStyle(.yellow)
            }
        }
        .lightsCard()
    }

    private func quick(_ t: TreeLights) -> some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(t.quick) { q in
                    Button { model.run(q.name) { try await TreeAPI.send("quick", ["id": q.id]) } } label: {
                        Label(q.name, systemImage: q.symbol ?? "circle").font(.subheadline.weight(.semibold))
                            .padding(.horizontal, 14).padding(.vertical, 10)
                            .background(.white.opacity(0.1), in: Capsule())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .sensoryFeedback(.impact, trigger: model.tree)
    }

    private func targetPicker(_ t: TreeLights) -> some View {
        Picker("Lights", selection: $model.target) {
            Text("Both").tag("all")
            ForEach(t.outputs) { Text($0.name).tag($0.id) }
        }
        .pickerStyle(.segmented)
    }

    private var targetName: String {
        model.target == "all" ? "the whole tree" : (model.tree?.outputs.first { $0.id == model.target }?.name ?? "the tree")
    }

    // MARK: vibes

    private func vibes(_ t: TreeLights) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            SectionTitle("Vibes")
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], spacing: 10) {
                ForEach(t.vibes) { v in
                    let on = t.vibe == v.id
                    Button { model.run("\(v.name) on \(targetName)") { try await TreeAPI.send("vibe", model.aim(["id": v.id])) } } label: {
                        VStack(alignment: .leading, spacing: 6) {
                            HStack {
                                Image(systemName: v.symbol ?? "sparkles").font(.title3)
                                Spacer()
                                if on { Image(systemName: "checkmark.circle.fill") }
                            }
                            Text(v.name).font(.subheadline.weight(.bold))
                            Text(v.detail ?? "").font(.caption2).foregroundStyle(.white.opacity(0.75)).lineLimit(2, reservesSpace: true)
                        }
                        .padding(12).frame(maxWidth: .infinity, alignment: .leading)
                        .foregroundStyle(.white)
                        .background(LinearGradient(colors: swatch(v.swatch).map { $0.opacity(on ? 0.85 : 0.45) }, startPoint: .topLeading, endPoint: .bottomTrailing),
                                    in: RoundedRectangle(cornerRadius: 16))
                        .overlay(RoundedRectangle(cornerRadius: 16).stroke(.white.opacity(on ? 0.9 : 0), lineWidth: 2))
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(v.name).accessibilityHint(v.detail ?? "")
                }
            }
        }
    }

    private func swatch(_ hexes: [String]?) -> [Color] {
        let c = (hexes ?? []).compactMap { Color(hexString: $0) }
        return c.isEmpty ? [.orange, .red] : (c.count == 1 ? [c[0], c[0].opacity(0.6)] : c)
    }

    // MARK: colors

    private func colors(_ t: TreeLights) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            SectionTitle("Colors")
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 52), spacing: 10)], spacing: 12) {
                ForEach(t.colors) { c in
                    Button { model.run("\(c.name) on \(targetName)") { try await TreeAPI.send("color", model.aim(["color": c.id])) } } label: {
                        VStack(spacing: 4) {
                            Circle().fill(Color(hexString: c.hex) ?? .white).frame(width: 40, height: 40)
                                .overlay(Circle().stroke(.white.opacity(0.35), lineWidth: 1))
                                .shadow(color: (Color(hexString: c.hex) ?? .white).opacity(0.7), radius: 6)
                            Text(c.name).font(.caption2).lineLimit(1).minimumScaleFactor(0.7)
                        }
                    }
                    .buttonStyle(.plain).accessibilityLabel(c.name)
                }
                VStack(spacing: 4) {
                    ColorPicker("Any color", selection: $custom, supportsOpacity: false).labelsHidden().frame(width: 40, height: 40)
                    Text("Any").font(.caption2)
                }
            }
            .onChange(of: custom) { _, c in
                let hex = c.hexRGB
                Task {
                    try? await Task.sleep(for: .milliseconds(450))
                    guard custom.hexRGB == hex else { return }
                    model.run { try await TreeAPI.send("color", model.aim(["color": hex])) }
                }
            }
        }
        .lightsCard()
    }

    // MARK: effects

    private func effects(_ t: TreeLights) -> some View {
        let groups = t.effects.reduce(into: [String]()) { if let g = $1.group, !$0.contains(g) { $0.append(g) } }
        let cur = model.shown
        let climbs = t.effects.first { $0.id == cur?.effect }?.climbs == true
        return VStack(alignment: .leading, spacing: 12) {
            SectionTitle("Effects")
            ForEach(groups, id: \.self) { g in
                VStack(alignment: .leading, spacing: 6) {
                    Text(g).font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(t.effects.filter { $0.group == g }) { e in
                                chip(e.name, on: cur?.effect == e.id, symbol: e.climbs == true ? "arrow.up.forward" : nil) {
                                    model.run("\(e.name) on \(targetName)") { try await TreeAPI.send("effect", model.aim(["effect": e.id])) }
                                }
                            }
                        }
                    }
                }
            }
            if !t.palettes.isEmpty {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Palette").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(t.palettes) { p in
                                chip(p.name, on: cur?.palette == p.id) {
                                    model.run { try await TreeAPI.send("effect", model.aim(["palette": p.id])) }
                                }
                            }
                        }
                    }
                }
            }
            slider("Speed", value: $speed, symbol: "hare") { model.run { try await TreeAPI.send("effect", model.aim(["speed": Int(speed)])) } }
            slider("Size", value: $size, symbol: "circle.grid.3x3") { model.run { try await TreeAPI.send("effect", model.aim(["size": Int(size)])) } }
            if climbs {
                Picker("Direction", selection: Binding(get: { cur?.down == true }, set: { down in
                    model.run(down ? "Falling from the top" : "Climbing from the bottom") {
                        try await TreeAPI.send("effect", model.aim(["down": down]))
                    }
                })) {
                    Label("Climb up", systemImage: "arrow.up").tag(false)
                    Label("Fall down", systemImage: "arrow.down").tag(true)
                }
                .pickerStyle(.segmented)
            }
            if let cur, let name = cur.effectName {
                Text("\(model.target == "all" ? cur.name : "Now"): \(name)\(cur.paletteName.map { " · \($0)" } ?? "")")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
        .lightsCard()
    }

    private func chip(_ title: String, on: Bool, symbol: String? = nil, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 4) {
                if let symbol { Image(systemName: symbol).font(.caption2) }
                Text(title)
            }
            .font(.subheadline.weight(on ? .bold : .regular))
            .padding(.horizontal, 12).padding(.vertical, 8)
            .foregroundStyle(on ? .black : .white)
            .background(on ? AnyShapeStyle(.white) : AnyShapeStyle(.white.opacity(0.1)), in: Capsule())
        }
        .buttonStyle(.plain)
    }

    private func slider(_ title: String, value: Binding<Double>, symbol: String, done: @escaping () -> Void) -> some View {
        HStack(spacing: 10) {
            Label(title, systemImage: symbol).font(.subheadline).frame(width: 90, alignment: .leading)
            Slider(value: value, in: 0...100) { editing in if !editing { done() } }.tint(.orange)
        }
    }

    // MARK: presets

    private func presets(_ t: TreeLights) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                SectionTitle("Presets")
                Spacer()
                if t.canSave == true {
                    Button("Save this look", systemImage: "plus.circle") { presetName = ""; naming = true }.font(.subheadline)
                }
            }
            if t.presets.isEmpty {
                Text(t.canSave == true ? "Set up a look you like, then save it here." : "No saved looks yet. A grown-up can save one.")
                    .font(.subheadline).foregroundStyle(.secondary)
            } else {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 140), spacing: 8)], spacing: 8) {
                    ForEach(t.presets) { p in
                        Button { model.run(p.name) { try await TreeAPI.send("presets/\(p.id)/apply") } } label: {
                            Label(p.name, systemImage: "star.fill").font(.subheadline.weight(.semibold)).lineLimit(1)
                                .frame(maxWidth: .infinity, minHeight: 44)
                                .background(.white.opacity(0.1), in: RoundedRectangle(cornerRadius: 12))
                        }
                        .buttonStyle(.plain)
                        .contextMenu {
                            if t.canSave == true {
                                Button("Delete \(p.name)", systemImage: "trash", role: .destructive) {
                                    model.run("Deleted \(p.name)") { try await TreeAPI.delete(preset: p.id) }
                                }
                            }
                        }
                    }
                }
            }
        }
        .lightsCard()
    }

    // MARK: strands

    private func strands(_ t: TreeLights) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            SectionTitle("Strands")
            ForEach(t.outputs) { o in
                HStack(spacing: 10) {
                    HStack(spacing: -4) {
                        ForEach(Array((o.colors ?? []).prefix(3).enumerated()), id: \.offset) { _, h in
                            Circle().fill(Color(hexString: h) ?? .gray).frame(width: 14, height: 14).overlay(Circle().stroke(.black, lineWidth: 1))
                        }
                    }
                    VStack(alignment: .leading, spacing: 2) {
                        Text(o.name).font(.body.weight(.medium))
                        Text([o.effectName, o.leds.map { "\($0) lights" }, o.down == true ? "falling" : nil].compactMap { $0 }.joined(separator: " · "))
                            .font(.caption).foregroundStyle(.secondary)
                    }
                    Spacer()
                    Toggle(o.name, isOn: Binding(get: { o.on && t.on }, set: { on in
                        model.run(on ? "\(o.name) on" : "\(o.name) off") { try await TreeAPI.send("power", ["on": on, "output": o.id]) }
                    }))
                    .labelsHidden().tint(.green)
                }
            }
        }
        .lightsCard()
    }
}

/// The tree drawn from its strands: each output's colors in dots spiralling up a cone, bottom to top,
/// with the C9s as bigger bulbs.
struct TreeHeader: View {
    let tree: TreeLights

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 15, paused: !tree.on)) { ctx in
            Canvas { g, size in
                let t = ctx.date.timeIntervalSinceReferenceDate
                let w = size.width, h = size.height
                let top = CGPoint(x: w / 2, y: 12), baseY = h - 18
                var cone = Path()
                cone.move(to: top); cone.addLine(to: CGPoint(x: w / 2 + h * 0.36, y: baseY)); cone.addLine(to: CGPoint(x: w / 2 - h * 0.36, y: baseY)); cone.closeSubpath()
                g.fill(cone, with: .linearGradient(Gradient(colors: [Color(red: 0.05, green: 0.25, blue: 0.12), Color(red: 0.02, green: 0.12, blue: 0.06)]),
                                                   startPoint: top, endPoint: CGPoint(x: w / 2, y: baseY)))
                g.fill(Path(CGRect(x: w / 2 - 7, y: baseY, width: 14, height: 14)), with: .color(Color(red: 0.3, green: 0.18, blue: 0.08)))
                for (k, o) in tree.outputs.enumerated() {
                    let cols = (o.colors ?? []).filter { $0 != "#000000" }.compactMap { Color(hexString: $0) }
                    let palette = cols.isEmpty ? [Color.orange] : cols
                    let n = k == 0 ? 70 : 26
                    let turns = k == 0 ? 6.0 : 4.0
                    let lit = tree.on && o.on
                    for i in 0..<n {
                        let f = Double(i) / Double(n - 1)                       // 0 bottom, 1 top
                        let y = baseY - 6 - f * (baseY - top.y - 14)
                        let r = (1 - f) * h * 0.34
                        let a = f * turns * 2 * .pi + Double(k) * .pi
                        guard sin(a) > -0.35 else { continue }                  // the back of the tree
                        let x = w / 2 + cos(a) * r
                        var on = lit
                        if lit, let e = o.effect, ["fill_up", "sweep", "stripes", "meteor", "rockets", "drip", "rainbow", "firefly", "chase"].contains(e) {
                            let phase = (t * 0.25).truncatingRemainder(dividingBy: 1)
                            let pos = o.down == true ? 1 - f : f
                            on = abs(pos - phase) < 0.35 || e == "rainbow" || e == "stripes"
                        } else if lit, let e = o.effect, e.contains("twinkle") || e == "sparkle" || e == "glitter" {
                            on = sin(t * 3 + Double(i) * 1.7) > -0.3
                        }
                        let c = palette[(i + (o.effect == "stripes" ? Int(t * 4) : 0)) % palette.count]
                        let d: CGFloat = k == 0 ? 4 : 9
                        let rect = CGRect(x: x - d / 2, y: y - d / 2, width: d, height: d)
                        if on {
                            g.fill(Path(ellipseIn: rect.insetBy(dx: -d * 0.8, dy: -d * 0.8)), with: .color(c.opacity(0.25)))
                            g.fill(Path(ellipseIn: rect), with: .color(c))
                        } else {
                            g.fill(Path(ellipseIn: rect), with: .color(.white.opacity(0.08)))
                        }
                    }
                }
                let star = Path(ellipseIn: CGRect(x: top.x - 7, y: top.y - 7, width: 14, height: 14))
                g.fill(star, with: .color(tree.on ? .yellow : .gray.opacity(0.4)))
            }
        }
        .frame(height: 220)
        .frame(maxWidth: .infinity)
        .background(.white.opacity(0.04), in: RoundedRectangle(cornerRadius: 22))
        .accessibilityLabel(tree.on ? "\(tree.name): \(tree.summary ?? "on")" : "\(tree.name): off")
    }
}

extension Color {
    /// "#RRGGBB" for the hub.
    var hexRGB: String {
        var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
        UIColor(self).getRed(&r, green: &g, blue: &b, alpha: &a)
        func c(_ v: CGFloat) -> Int { max(0, min(255, Int((v * 255).rounded()))) }
        return String(format: "#%02X%02X%02X", c(r), c(g), c(b))
    }
}
