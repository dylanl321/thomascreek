import Foundation

/// How much of each weather there is at the house, as the hub says it (`weather.sky` of `/v1/home`, hub/wallsky.py).
struct SkyWeather: Codable, Hashable {
    /// Each from 0, none, to 1.
    var clouds = 0.0, rain = 0.0, snow = 0.0, fog = 0.0
    /// Miles an hour across the sky, below zero to the left.
    var wind = 0.0
    var thunder = false
    /// Degrees past the new moon: 180 is full.
    var moon = 180.0
    /// Minutes ahead of UTC at the house, so a phone far away shows the house's hour.
    var zone: Double?

    private enum CodingKeys: String, CodingKey { case clouds, rain, snow, fog, wind, thunder, moon, zone }

    init(clouds: Double = 0, rain: Double = 0, snow: Double = 0, fog: Double = 0, wind: Double = 0, thunder: Bool = false,
         moon: Double = 180, zone: Double? = nil) {
        self.clouds = clouds; self.rain = rain; self.snow = snow; self.fog = fog
        self.wind = wind; self.thunder = thunder; self.moon = moon; self.zone = zone
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        func part(_ k: CodingKeys) -> Double { min(1, max(0, (try? c.decodeIfPresent(Double.self, forKey: k)) ?? 0)) }
        clouds = part(.clouds); rain = part(.rain); snow = part(.snow); fog = part(.fog)
        wind = min(80, max(-80, (try? c.decodeIfPresent(Double.self, forKey: .wind)) ?? 0))
        thunder = (try? c.decodeIfPresent(Bool.self, forKey: .thunder)) ?? false
        moon = (try? c.decodeIfPresent(Double.self, forKey: .moon)) ?? 180
        zone = try? c.decodeIfPresent(Double.self, forKey: .zone)
    }

    /// Minutes after midnight at the house.
    func minute(at date: Date) -> Double {
        let ahead: Double = zone ?? Double(TimeZone.current.secondsFromGMT(for: date)) / 60
        let m = (date.timeIntervalSince1970 / 60 + ahead).truncatingRemainder(dividingBy: 1440)
        return m < 0 ? m + 1440 : m
    }
}

struct SkyColor: Hashable {
    var r, g, b: Double
    init(_ r: Double, _ g: Double, _ b: Double) { self.r = r; self.g = g; self.b = b }
    init(_ hex: UInt32) { self.init(Double(hex >> 16 & 255) / 255, Double(hex >> 8 & 255) / 255, Double(hex & 255) / 255) }
    func mix(_ o: SkyColor, _ t: Double) -> SkyColor { SkyColor(r + (o.r - r) * t, g + (o.g - g) * t, b + (o.b - b) * t) }
}

/// One minute's sky, ready to draw: its colours, where the sun and the moon stand and how the clouds are lit. The same
/// sums as the wall tablets' `WallSky.scene` (tc-shared). Places run from 0 to 1, from the left and from the top.
struct SkyScene {
    var top, bottom, cloudLit, cloudShade: SkyColor
    /// 0 by day, 1 at night.
    var dark: Double
    var sunX, sunY, sun, moonX, moonY, moon, stars: Double

    private typealias Pair = (SkyColor, SkyColor)
    private static let night: Pair = (.init(0x0A0F24), .init(0x1C2752))
    private static let dawn: Pair = (.init(0x34406F), .init(0xE59A72))
    private static let day: Pair = (.init(0x2C78B8), .init(0x8FC4E8))
    private static let dusk: Pair = (.init(0x2C2A5C), .init(0xD9775C))
    private static let greyDay: Pair = (.init(0x566C7D), .init(0x97A9B6))
    private static let greyNight: Pair = (.init(0x0F141F), .init(0x28313F))

    /// Minutes after midnight in the house's time ("2026-12-23T07:38").
    static func minutes(_ iso: String?) -> Double? {
        guard let t = iso?.split(separator: "T").dropFirst().first, t.count >= 5 else { return nil }
        let p = t.prefix(5).split(separator: ":")
        guard p.count == 2, let h = Int(p[0]), let m = Int(p[1]), (0..<24).contains(h), (0..<60).contains(m) else { return nil }
        return Double(h * 60 + m)
    }

    init(minute: Double, sunrise: String?, sunset: String?, weather w: SkyWeather) {
        let rise = Self.minutes(sunrise) ?? 405
        let set = Self.minutes(sunset).flatMap { $0 > rise ? $0 : nil } ?? 1110
        let wet = max(w.rain, w.snow * 0.5)
        let grey = Self.clamp(max(w.clouds * w.clouds * 0.75, w.fog, wet > 0 ? wet * 0.3 + 0.55 : 0), 0, 0.9)

        let frames: [(Double, Pair)] = [(rise - 45, Self.night), (rise, Self.dawn), (rise + 60, Self.day),
                                        (set - 75, Self.day), (set, Self.dusk), (set + 45, Self.night)]
        var c = Self.night
        if let i = frames.lastIndex(where: { $0.0 <= minute }), i < frames.count - 1 {
            let (a, from) = frames[i], (b, to) = frames[i + 1]
            c = Self.mix(from, to, b > a ? (minute - a) / (b - a) : 1)
        }
        c = Self.mix(c, minute < rise - 15 || minute > set + 15 ? Self.greyNight : Self.greyDay, grey)
        top = c.0; bottom = c.1

        dark = Self.clamp((minute < rise ? rise - minute : minute > set ? minute - set : 0) / 45, 0, 1)
        // The sun is near the ground.
        let low = Self.clamp(1 - min(minute - rise, set - minute) / 75, 0, 1) * (1 - dark)
        let clear = 1 - w.fog
        let day = (minute - rise) / (set - rise)
        sunX = 0.08 + 0.84 * day; sunY = Self.arc(day); sun = (0...1).contains(day) ? clear : 0
        // The moon is highest at noon when new, at midnight when full, and up for about half a day.
        var past = (minute - 720 - w.moon * 4).truncatingRemainder(dividingBy: 1440)
        if past > 720 { past -= 1440 }
        if past < -720 { past += 1440 }
        let up = 0.5 + past / 744
        moonX = 0.08 + 0.84 * up; moonY = Self.arc(up); moon = (0...1).contains(up) ? dark * clear : 0
        stars = dark * clear * (1 - wet)

        let rainy = min(0.85, wet * 0.6 + (w.thunder ? 0.2 : 0))
        cloudLit = SkyColor(0xF6F8FB).mix(.init(0xFFC9A0), low * 0.8).mix(.init(0x46536F), dark)
            .mix(SkyColor(0x7C8A98).mix(.init(0x2C3649), dark), rainy)
        cloudShade = SkyColor(0xA9B9C8).mix(.init(0x9B7488), low * 0.8).mix(.init(0x161D2E), dark)
            .mix(SkyColor(0x4E5B68).mix(.init(0x0D121D), dark), rainy)
    }

    /// How far down the sky something stands that rises at 0, is highest at a half and sets at 1.
    private static func arc(_ at: Double) -> Double { 0.78 - 0.62 * sin(.pi * clamp(at, 0, 1)) }
    private static func clamp(_ v: Double, _ a: Double, _ b: Double) -> Double { min(b, max(a, v)) }
    private static func mix(_ a: Pair, _ b: Pair, _ t: Double) -> Pair { (a.0.mix(b.0, t), a.1.mix(b.1, t)) }
}
