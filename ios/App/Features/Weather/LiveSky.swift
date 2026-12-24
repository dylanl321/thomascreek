import SwiftUI
import UIKit

// The weather outside, moving, at the top of Home (Dylan, Dec 24 2026: "Add real weather effects to the main home view").
// The hub says how much there is of each thing (`weather.sky`); the wall tablets draw the same numbers.
// To look at one: launch a debug build with `-sky rain@22:00` (clear, clouds, overcast, rain, storm, snow, fog, wind).

/// The sky behind the house in Home's picture, and what falls in front of it. Goes over the picture, under the words.
struct HeroSky: View {
    let weather: HomeSnapshot.Weather
    /// The picture as shown, once it's there.
    let art: UIImage?
    @State private var mask: UIImage?

    var body: some View {
        LiveSky(weather: weather, scrolls: true) { sky in
            if let mask {
                sky.mask { Color.clear.overlay { Image(uiImage: mask).resizable().scaledToFill() }.clipped() }
            }
        }
        .task(id: art.map { ObjectIdentifier($0) }) {
            guard let art else { return }
            mask = await Task.detached(priority: .userInitiated) { SkyMask.of(art) }.value
        }
    }
}

/// The page's plain background with a breath of the weather at the top, for a Home without the house picture.
struct SkyBackdrop: View {
    @Environment(HomeStore.self) private var store
    @Environment(\.colorScheme) private var scheme

    var body: some View {
        ZStack(alignment: .top) {
            Theme.bg
            if let w = store.home?.weather, w.sky != nil {
                // Faint enough for the page's own text colours, dark on light and light on dark.
                LiveSky(weather: w, scrolls: false) { $0 }
                    .opacity(scheme == .dark ? 0.42 : 0.2)
                    .frame(height: 340)
                    .mask { LinearGradient(colors: [.black, .black, .clear], startPoint: .top, endPoint: .bottom) }
            }
        }
        .ignoresSafeArea()
    }
}

/// Draws the sky and hands it to `cut` to be shaped; what falls goes over that.
struct LiveSky<Cut: View>: View {
    let weather: HomeSnapshot.Weather
    /// It is part of a page that scrolls, so it can leave the screen.
    let scrolls: Bool
    @ViewBuilder let cut: (AnyView) -> Cut
    @Environment(\.scenePhase) private var phase
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var seen = true
    @State private var clouds: [Image] = []

    var body: some View {
        if let sky = SkyRehearsal.weather ?? weather.sky {
            TimelineView(.animation(minimumInterval: 1 / 30, paused: !moves)) { tl in
                let minute = SkyRehearsal.minute ?? sky.minute(at: tl.date)
                let painter = SkyPainter(weather: sky,
                                         scene: SkyScene(minute: minute, sunrise: weather.sunrise, sunset: weather.sunset, weather: sky),
                                         t: tl.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy: 86400),
                                         lightning: moves)
                ZStack {
                    cut(AnyView(Canvas { g, size in painter.sky(&g, size, clouds: clouds) }))
                    Canvas { g, size in painter.falling(&g, size) }
                }
                .task(id: CloudArt.Tint(painter.scene)) {
                    let tint = CloudArt.Tint(painter.scene)
                    let made = await Task.detached(priority: .userInitiated) { CloudArt.make(tint) }.value
                    if !Task.isCancelled { clouds = made.map { Image(decorative: $0, scale: 1) } }
                }
            }
            .onScrollVisibilityChange(threshold: 0.02) { on in if scrolls { seen = on } }
            .allowsHitTesting(false)
            .accessibilityHidden(true)
        }
    }

    /// Stands still when nobody sees it, and where the person or the phone asks for less.
    private var moves: Bool {
        seen && phase == .active && !reduceMotion && !ProcessInfo.processInfo.isLowPowerModeEnabled
            && ProcessInfo.processInfo.thermalState.rawValue < ProcessInfo.ThermalState.serious.rawValue
    }
}

// MARK: - Drawing

/// One frame. Sizes are in points; nothing is kept between frames, everything follows from the clock.
struct SkyPainter {
    let weather: SkyWeather
    let scene: SkyScene
    let t: Double
    let lightning: Bool

    private static let bits: [(a: Double, b: Double, z: Double, v: Double)] = {
        var r = Roll(5)
        return (0..<400).map { _ in (r.next(), r.next(), r.next(), r.next()) }
    }()

    // Behind the house.
    func sky(_ g: inout GraphicsContext, _ size: CGSize, clouds art: [Image]) {
        let w = Double(size.width), h = Double(size.height), all = Path(CGRect(origin: .zero, size: size))
        let cover = weather.clouds
        g.fill(all, with: .linearGradient(Gradient(colors: [Color(scene.top), Color(scene.bottom)]),
                                          startPoint: .zero, endPoint: CGPoint(x: 0, y: h * 0.85)))
        stars(&g, w, h)

        let through = 1 - 0.8 * cover * cover
        if scene.sun > 0 {
            let at = CGPoint(x: (0.12 + 0.76 * scene.sunX) * w, y: scene.sunY * h * 0.9)
            glow(&g, all, at, h * 1.1, SkyColor(0xFFECC4), 0.75 * through * scene.sun)
            g.fill(disc(at, 12), with: .color(Color(SkyColor(0xFFF6DE), scene.sun * (1 - pow(cover, 4)))))
        }
        if scene.moon > 0 {
            let at = CGPoint(x: scene.moonX * w, y: scene.moonY * h * 0.9), turn = weather.moon * .pi / 180
            glow(&g, all, at, 70, SkyColor(0x96AFE6), 0.55 * (0.5 - 0.5 * cos(turn)) * scene.moon * through)
            g.fill(moon(at, 10, turn), with: .color(Color(SkyColor(0xF1EFE2), scene.moon * (1 - 0.9 * pow(cover, 4)))))
        }

        let veil = smooth(0.6, 1, cover)
        if veil > 0 {
            g.fill(all, with: .linearGradient(Gradient(colors: [Color(scene.cloudShade, 0.55 * veil), Color(scene.cloudLit, 0.35 * veil)]),
                                              startPoint: .zero, endPoint: CGPoint(x: 0, y: h * 0.8)))
        }
        if cover >= 0.1, !art.isEmpty {
            var r = Roll(21)
            let many = Int((1 + cover * 9).rounded()), blows = weather.wind < 0 ? -1.0 : 1.0
            let breadth = min(w, 480)
            for i in 0..<many {
                let z = r.next(), x0 = r.next(), y0 = r.next()
                let cw: Double = breadth * (0.38 + 0.5 * z) * (1 + 0.35 * veil) * (w > 480 ? 1.25 : 1)
                let pace = blows * (1.2 + 0.45 * abs(weather.wind)) * (0.5 + 0.7 * z)
                let lap: Double = w + cw, from: Double = (x0 + Double(i) / Double(many)) * lap
                let x: Double = wrap(from + t * pace, lap) - cw, y: Double = h * (-0.08 + 0.42 * y0 * (1 - 0.3 * z))
                var one = g
                one.opacity = 0.55 + 0.45 * z
                one.draw(art[i % art.count], in: CGRect(x: x, y: y, width: cw, height: cw * 0.4))
            }
        }
        if weather.fog > 0 { g.fill(all, with: .color(Color(mist, 0.55 * weather.fog))) }
        let f = flash
        if f.light > 0.02 {
            g.fill(all, with: .color(Color(SkyColor(0xBECDFF), 0.28 * f.light)))
            bolt(&g, w, h, f)
        }
    }

    // In front of the house.
    func falling(_ g: inout GraphicsContext, _ size: CGSize) {
        let w = Double(size.width), h = Double(size.height), light = 1 - 0.4 * scene.dark
        let much = min(2.2, max(1, w / 361))
        if weather.fog > 0 {
            let c = Color(mist, 0.42 * weather.fog), none = Color(mist, 0)
            for i in 0..<3 {
                let y = h * (0.35 + 0.12 * Double(i))
                g.fill(Path(CGRect(x: 0, y: y, width: w, height: h * 0.4)), with: .linearGradient(Gradient(colors: [none, c, none]),
                    startPoint: CGPoint(x: 0, y: y), endPoint: CGPoint(x: 0, y: y + h * 0.4)))
            }
        }
        if weather.rain > 0 {
            // Three depths, each drawn in one go.
            var depth = [Path(), Path(), Path()]
            for d in Self.bits.prefix(Int((40 + 130 * weather.rain) * much)) {
                let near = 0.45 + 0.55 * d.z, vx = weather.wind * 4 * near, vy = (330 + 110 * weather.rain) * near
                let x = wrap(d.a * (w + 60) + t * vx, w + 60) - 30, y = wrap(d.b * (h + 40) + t * vy, h + 40) - 20
                let long = (8 + 8 * weather.rain) * near / hypot(vx, vy)
                let k = min(2, Int(d.z * 3))
                depth[k].move(to: CGPoint(x: x, y: y))
                depth[k].addLine(to: CGPoint(x: x - vx * long, y: y - vy * long))
            }
            for (k, path) in depth.enumerated() {
                let near = 0.55 + 0.18 * Double(k)
                g.stroke(path, with: .color(Color(SkyColor(0.80 * light, 0.87 * light, 0.96 * light), 0.25 + 0.4 * near * near)),
                         lineWidth: 0.6 + 0.6 * near)
            }
        }
        if weather.snow > 0 {
            var depth = [Path(), Path(), Path()]
            for d in Self.bits.prefix(Int((40 + 110 * weather.snow) * much)) {
                let near = 0.4 + 0.6 * d.z, sway = 6 * sin(t * (0.5 + d.v) + d.v * 6.28)
                let x = wrap(d.a * (w + 20) + t * weather.wind * 1.6 * near + sway, w + 20) - 10
                let y = wrap(d.b * (h + 10) + t * (20 + 12 * weather.snow) * near, h + 10) - 5
                depth[min(2, Int(d.z * 3))].addPath(disc(CGPoint(x: x, y: y), 0.7 + 1.5 * near))
            }
            for (k, path) in depth.enumerated() {
                let near = 0.5 + 0.2 * Double(k)
                g.fill(path, with: .color(Color(SkyColor(0.96 * light, 0.97 * light, light), 0.35 + 0.6 * near * near)))
            }
        } else if weather.rain == 0, abs(weather.wind) >= 18 {
            for d in Self.bits.prefix(7) {   // a few leaves on a windy day
                let x = wrap(d.a * (w + 20) + t * weather.wind * 3.4 * (0.6 + 0.4 * d.v), w + 20) - 10
                let y = wrap(d.b * h + t * (14 + 12 * d.v) + 10 * sin(t * (0.8 + d.v) + d.v * 6), h)
                let turn = t * (1 + 2 * d.v) + d.v * 6, thin = 1.2 + 1.6 * abs(sin(turn * 0.7))
                var one = g
                one.translateBy(x: x, y: y)
                one.rotate(by: .radians(turn))
                one.fill(Path(ellipseIn: CGRect(x: -4, y: -thin, width: 8, height: 2 * thin)),
                         with: .color(Color(SkyColor(0.75 * light, 0.48 * light, 0.23 * light), 0.9)))
            }
        }
    }

    private var mist: SkyColor { scene.cloudShade.mix(scene.cloudLit, 0.6) }

    private func stars(_ g: inout GraphicsContext, _ w: Double, _ h: Double) {
        guard scene.stars > 0.05 else { return }
        var r = Roll(7)
        for _ in 0..<70 {
            let x = r.next(), y = r.next(), z = r.next(), v = r.next()
            let twinkle: Double = 0.8 + 0.2 * sin(t * (0.6 + 1.6 * v) + v * 40)
            let bright: Double = scene.stars * (1 - 0.8 * weather.clouds) * (0.35 + 0.65 * z * z) * twinkle
            g.fill(disc(CGPoint(x: x * w, y: y * h * 0.8), 0.5 + 0.8 * z * z), with: .color(Color(SkyColor(0xEBF2FF), bright)))
        }
    }

    private func glow(_ g: inout GraphicsContext, _ all: Path, _ at: CGPoint, _ r: Double, _ c: SkyColor, _ a: Double) {
        g.fill(all, with: .radialGradient(Gradient(stops: [.init(color: Color(c, a), location: 0), .init(color: Color(c, a * 0.35), location: 0.4),
                                                          .init(color: Color(c, 0), location: 1)]), center: at, startRadius: 0, endRadius: r))
    }

    /// The lit side of the moon: from the edge on that side to the line between day and night.
    private func moon(_ at: CGPoint, _ r: Double, _ turn: Double) -> Path {
        let side = sin(turn) >= 0 ? 1.0 : -1.0, steps = 24
        var p = Path()
        for i in 0...(2 * steps) {
            let edge = i <= steps, a = (Double(edge ? i : 2 * steps - i) / Double(steps) - 0.5) * .pi
            let x = side * r * cos(a) * (edge ? 1 : cos(turn))
            let q = CGPoint(x: at.x + x, y: at.y + r * sin(a))
            if i == 0 { p.move(to: q) } else { p.addLine(to: q) }
        }
        p.closeSubpath()
        return p
    }

    // MARK: lightning

    private struct Flash { var light = 0.0, x = 0.5, seed: UInt32 = 0 }

    /// About every quarter of a minute, two soft flashes, never a flicker.
    private var flash: Flash {
        guard weather.thunder, lightning else { return Flash() }
        let turn = floor(t / 15)
        var r = Roll(UInt32(turn) &* 2_654_435_761 &+ 3)
        let start = 1 + 11 * r.next(), x = 0.15 + 0.7 * r.next(), age = t - turn * 15 - start
        guard age >= 0, age < 1.2 else { return Flash() }
        return Flash(light: 0.8 * exp(-7 * age) + (age > 0.35 ? 0.45 * exp(-6 * (age - 0.35)) : 0), x: x, seed: UInt32(turn))
    }

    private func bolt(_ g: inout GraphicsContext, _ w: Double, _ h: Double, _ f: Flash) {
        var r = Roll(f.seed &+ 11), at = CGPoint(x: f.x * w, y: 0.05 * h)
        for i in 0..<12 {
            let next = CGPoint(x: at.x + (r.next() - 0.5) * 18, y: at.y + h * 0.055)
            var line = Path()
            line.move(to: at); line.addLine(to: next)
            g.stroke(line, with: .color(Color(SkyColor(0xEEF2FF), min(1, 1.2 * f.light))),
                     style: StrokeStyle(lineWidth: 2.2 * (1 - 0.7 * Double(i) / 12), lineCap: .round))
            at = next
        }
    }

    private func disc(_ c: CGPoint, _ r: Double) -> Path { Path(ellipseIn: CGRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r)) }
    private func wrap(_ v: Double, _ n: Double) -> Double { let r = v.truncatingRemainder(dividingBy: n); return r < 0 ? r + n : r }
}

private func smooth(_ a: Double, _ b: Double, _ x: Double) -> Double {
    let v = min(1, max(0, (x - a) / (b - a)))
    return v * v * (3 - 2 * v)
}

/// The same dice every time, so the clouds and stars stay where they were.
private struct Roll {
    private var s: UInt32
    init(_ seed: UInt32) { s = seed }
    mutating func next() -> Double { s = s &* 1_664_525 &+ 1_013_904_223; return Double(s) / 4_294_967_296 }
}

private extension Color {
    init(_ c: SkyColor, _ a: Double = 1) { self.init(.sRGB, red: c.r, green: c.g, blue: c.b, opacity: a) }
}

// MARK: - Clouds

/// Three soft clouds, shaped once and coloured again when the light changes.
enum CloudArt {
    static let width = 240, height = 96

    /// The light, coarse enough that a sunset colours them every minute or so and not every frame.
    struct Tint: Hashable {
        var lit, shade: SkyColor
        init(_ s: SkyScene) {
            func step(_ c: SkyColor) -> SkyColor { SkyColor((c.r * 24).rounded() / 24, (c.g * 24).rounded() / 24, (c.b * 24).rounded() / 24) }
            lit = step(s.cloudLit); shade = step(s.cloudShade)
        }
    }

    private static let shapes: [[(alpha: Double, bright: Double)]] = [11, 22, 33].map(shape)

    static func make(_ tint: Tint) -> [CGImage] {
        shapes.compactMap { shape in
            var px = [UInt8](repeating: 0, count: width * height * 4)
            for (i, p) in shape.enumerated() where p.alpha > 0 {
                let c = tint.shade.mix(tint.lit, p.bright)
                px[i * 4] = UInt8(c.r * p.alpha * 255); px[i * 4 + 1] = UInt8(c.g * p.alpha * 255)
                px[i * 4 + 2] = UInt8(c.b * p.alpha * 255); px[i * 4 + 3] = UInt8(p.alpha * 255)
            }
            return Pixels.image(px, width, height)
        }
    }

    private static func shape(_ seed: UInt32) -> [(alpha: Double, bright: Double)] {
        var r = Roll(seed)
        let n = 64, grid = (0..<(n * n)).map { _ in r.next() }
        func noise(_ x: Double, _ y: Double) -> Double {
            var sum = 0.0, part = 0.5, f = 1.0
            for o in 0..<5 {
                let px = x * f, py = y * f, i = Int(floor(px)), j = Int(floor(py))
                let u = smooth(0, 1, px - floor(px)), v = smooth(0, 1, py - floor(py))
                func at(_ a: Int, _ b: Int) -> Double {
                    let row: Int = ((b + o * 7) % n + n) % n, col: Int = ((a + o * 13) % n + n) % n
                    return grid[row * n + col]
                }
                let above: Double = at(i, j) * (1 - u) + at(i + 1, j) * u
                let below: Double = at(i, j + 1) * (1 - u) + at(i + 1, j + 1) * u
                sum += part * (above * (1 - v) + below * v)
                part /= 2; f *= 2
            }
            return sum
        }
        let w = Double(width), h = Double(height)
        func thick(_ x: Double, _ y: Double) -> Double {
            let u = (x / w - 0.5) * 2, v = (y / h - 0.58) * 2
            let flat: Double = v > 0 ? 2.6 : 1.25     // a cloud is flat below and heaped above
            let oval: Double = 1 - (u * u + v * v * flat)
            return noise(x / 34, y / 26) + oval * 0.85 - 0.78
        }
        var out: [(alpha: Double, bright: Double)] = []
        out.reserveCapacity(width * height)
        for row in 0..<height {
            for col in 0..<width {
                let x = Double(col), y = Double(row), q = thick(x, y)
                let across: Double = smooth(0, 0.12, x / w) * smooth(0, 0.12, 1 - x / w)
                let down: Double = smooth(0, 0.1, y / h) * smooth(0, 0.12, 1 - y / h)
                let alpha: Double = smooth(0, 0.34, q) * across * down
                // Lit from above: brighter where it is thinner toward the light.
                let slope: Double = alpha > 0 ? q - thick(x - 3, y - 7) : 0
                let bright: Double = min(1, max(0, 0.62 + slope * 1.5 - (y / h - 0.5) * 0.7))
                out.append((alpha, bright))
            }
        }
        return out
    }
}

private enum Pixels {
    static let space = CGColorSpace(name: CGColorSpace.sRGB)!
    static let layout = CGImageAlphaInfo.premultipliedLast.rawValue

    static func image(_ px: [UInt8], _ w: Int, _ h: Int) -> CGImage? {
        guard let data = CGDataProvider(data: Data(px) as CFData) else { return nil }
        return CGImage(width: w, height: h, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: w * 4, space: space,
                       bitmapInfo: CGBitmapInfo(rawValue: layout), provider: data, decode: nil, shouldInterpolate: true, intent: .defaultIntent)
    }
}

// MARK: - Where the sky is

/// Finds the sky in the house picture, so clouds pass behind the trees and the roof: whatever is bright and blue, less
/// and less toward the ground. Another picture with no such sky at the top gets no sky, only what falls in front.
enum SkyMask {
    static func of(_ picture: UIImage) -> UIImage? {
        guard picture.size.width > 0 else { return nil }
        let w = 800, h = Int((800 * picture.size.height / picture.size.width).rounded())
        guard h > 0, h < 4000 else { return nil }
        let format = UIGraphicsImageRendererFormat()
        format.scale = 1; format.preferredRange = .standard
        let size = CGSize(width: w, height: h)
        let small = UIGraphicsImageRenderer(size: size, format: format).image { _ in picture.draw(in: CGRect(origin: .zero, size: size)) }
        var px = [UInt8](repeating: 0, count: w * h * 4)
        let drawn = px.withUnsafeMutableBytes { raw -> Bool in
            guard let cg = small.cgImage, let ctx = CGContext(data: raw.baseAddress, width: w, height: h, bitsPerComponent: 8, bytesPerRow: w * 4,
                                                              space: Pixels.space, bitmapInfo: Pixels.layout) else { return false }
            ctx.draw(cg, in: CGRect(origin: .zero, size: size))
            return true
        }
        guard drawn else { return nil }
        var open = 0.0
        for y in 0..<h {
            let down = Double(y) / Double(h), dark = 0.30 - 0.12 * down, fade = 1 - 0.75 * smooth(0.45, 0.82, down)
            for x in 0..<w {
                let i = (y * w + x) * 4
                let r = Double(px[i]) / 255, g = Double(px[i + 1]) / 255, b = Double(px[i + 2]) / 255
                let light: Double = 0.3 * r + 0.59 * g + 0.11 * b
                let a: Double = smooth(dark - 0.1, dark + 0.02, light) * smooth(0.10, 0.20, b - r) * fade
                if y * 5 < h { open += a }
                let v = UInt8(a * 255)
                px[i] = v; px[i + 1] = v; px[i + 2] = v; px[i + 3] = v
            }
        }
        guard open / Double(w * h / 5) > 0.5 else { return nil }
        return Pixels.image(px, w, h).map { UIImage(cgImage: $0) }
    }
}

// MARK: - Trying one out

/// `-sky storm@21:00` as a launch argument of a debug build shows that weather at that hour; nothing in a release.
enum SkyRehearsal {
    #if DEBUG
    private static let ask = UserDefaults.standard.string(forKey: "sky")?.split(separator: "@").map(String.init) ?? []
    static let weather: SkyWeather? = switch ask.first {
    case "clear": SkyWeather(clouds: 0.05, wind: 4)
    case "clouds": SkyWeather(clouds: 0.45, wind: 9, moon: 120)
    case "overcast": SkyWeather(clouds: 1, wind: 6)
    case "rain": SkyWeather(clouds: 1, rain: 0.6, wind: 10)
    case "storm": SkyWeather(clouds: 1, rain: 0.9, wind: 16, thunder: true)
    case "snow": SkyWeather(clouds: 0.95, snow: 0.6, wind: 5)
    case "fog": SkyWeather(clouds: 0.6, fog: 0.7)
    case "wind": SkyWeather(clouds: 0.35, wind: 24)
    default: nil
    }
    static let minute: Double? = ask.count > 1 ? SkyScene.minutes("T\(ask[1])") : nil
    #else
    static let weather: SkyWeather? = nil
    static let minute: Double? = nil
    #endif
}
