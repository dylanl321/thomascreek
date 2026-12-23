import SwiftUI
import Observation

/// Today, who's home and bedtime, shared by Home, the kids' home, the bedtime screen and widgets.
@MainActor
@Observable
final class FamilyStore {
    static let shared = FamilyStore()

    var today: TodayInfo? = HubClient.saved("/v1/today")
    var people: [FamilyMember] = []
    var loadedAt: Date?
    /// Why the last Today load failed, while there's nothing to show yet.
    var error: String?
    private var loading = false

    var family: [FamilyMember] { people.isEmpty ? (today?.family ?? []) : people }

    func load(force: Bool = false) async {
        guard !loading else { return }
        if !force, let t = loadedAt, -t.timeIntervalSinceNow < 60 { return }
        loading = true
        defer { loading = false }
        do {
            let t: TodayInfo = try await HubClient.shared.get("/v1/today")
            today = t
            people = t.family ?? people
            loadedAt = .now
            error = nil
        } catch HubClient.HubError.cancelled {
        } catch {
            self.error = Self.message(error)
        }
    }

    /// Plain words for a failed family call. A 404 means the hub is older than this app.
    static func message(_ error: Error) -> String {
        if case HubClient.HubError.server(404, _) = error {
            return "This needs the latest hub update. It will work once the hub is updated."
        }
        return error.localizedDescription
    }

    func loadPresence() async {
        if let p: FamilyPresence = await hubQuiet("family presence", { try await HubClient.shared.get("/v1/family/presence") }) { people = p.people }
    }

    /// A child's bedtime from the last Today, with the clock checked locally so the screen dims on time
    /// even if the hub hasn't been asked for a while.
    var bedtimeActive: Bool {
        guard let b = today?.bedtime, b.enabled != false, let start = b.time, let wake = b.wake else { return false }
        if let ext = b.extendedUntil.flatMap(ISO.parse), ext > .now { return false }
        let m = Calendar.current.component(.hour, from: .now) * 60 + Calendar.current.component(.minute, from: .now)
        let s = Self.minutes(start), w = Self.minutes(wake)
        return m >= s || m < w
    }

    /// Minutes until a child's bedtime while the hub says it is wind-down, counted on the phone's clock so the
    /// number moves every minute between loads. Nil outside wind-down.
    var windDownLeft: Int? {
        guard let b = today?.bedtime, b.phase == "wind_down", !bedtimeActive else { return nil }
        let now = Date.now
        if let ext = b.extendedUntil.flatMap(ISO.parse), ext > now {
            return max(1, Int((ext.timeIntervalSince(now) / 60).rounded(.up)))
        }
        guard let start = b.time else { return b.countdown }
        let m = Calendar.current.component(.hour, from: now) * 60 + Calendar.current.component(.minute, from: now)
        let left = Self.minutes(start) - m
        return left > 0 ? left : nil
    }

    static func minutes(_ hhmm: String) -> Int {
        let p = hhmm.split(separator: ":").compactMap { Int($0) }
        return p.count == 2 ? p[0] * 60 + p[1] : 0
    }
}

/// The time of day as a sky: used behind Today, the welcome screens and bedtime.
struct SkyGradient: View {
    var part: String
    var body: some View {
        LinearGradient(colors: colors, startPoint: .top, endPoint: .bottom)
    }
    private var colors: [Color] {
        switch part {
        case "morning": [Color(red: 0.98, green: 0.78, blue: 0.55), Color(red: 0.55, green: 0.76, blue: 0.93)]
        case "afternoon": [Color(red: 0.36, green: 0.62, blue: 0.92), Color(red: 0.62, green: 0.84, blue: 0.96)]
        case "evening": [Color(red: 0.95, green: 0.55, blue: 0.38), Color(red: 0.36, green: 0.27, blue: 0.55)]
        default: [Color(red: 0.07, green: 0.09, blue: 0.22), Color(red: 0.18, green: 0.16, blue: 0.38)]
        }
    }

    /// Pale skies (morning, afternoon) need dark words; evening and night keep white.
    static func isLight(_ part: String) -> Bool { part == "morning" || part == "afternoon" }
    static func ink(_ part: String) -> Color { isLight(part) ? Color(red: 0.09, green: 0.11, blue: 0.2) : .white }

    static var nowPart: String {
        let h = Calendar.current.component(.hour, from: .now)
        return h < 12 ? "morning" : h < 17 ? "afternoon" : h < 21 ? "evening" : "night"
    }
}

/// Twinkling stars for night skies.
struct Stars: View {
    var count = 28
    @State private var on = false
    var body: some View {
        GeometryReader { g in
            ForEach(0..<count, id: \.self) { i in
                let x = CGFloat((i * 73) % 100) / 100, y = CGFloat((i * 37) % 60) / 100
                Circle().fill(.white).frame(width: i % 5 == 0 ? 3 : 2)
                    .position(x: x * g.size.width, y: y * g.size.height)
                    .opacity(on ? (i % 3 == 0 ? 0.3 : 0.9) : (i % 3 == 0 ? 0.9 : 0.35))
                    .animation(.easeInOut(duration: 1.6 + Double(i % 4) * 0.4).repeatForever(autoreverses: true), value: on)
            }
        }
        .allowsHitTesting(false)
        .onAppear { on = true }
    }
}
