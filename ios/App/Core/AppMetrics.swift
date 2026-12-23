import Foundation
import MetricKit
import UIKit

/// What this app did and what went wrong, sent to the hub's metrics (`POST /v1/metrics`, hub/metrics.py) in
/// batches: the app starting and how long the first screen took, tabs and screens opened, hub calls that failed
/// or were slow, and crashes and hangs from MetricKit (delivered on the next start). Kept in a small file until
/// the hub has them, so a crash or a stretch away from home loses nothing. Nothing here carries an address, a
/// token or a name: screens are named by their kind only (`camera`, never which camera).
@MainActor
final class AppMetrics: NSObject {
    static let shared = AppMetrics()

    private struct Event: Codable {
        var t: Int64
        var kind: String
        var name: String
        var ms: Double?
        var ok: Bool?
        var code: String?
        var msg: String?
        var stack: String?
        var attrs: [String: String]?
    }

    private var pending: [Event] = []
    private var sending = false
    private var timer: Timer?
    private var started = false
    private var lastScreen = ""
    private var lastShown: [String: Date] = [:]
    private let session = UUID().uuidString.lowercased()
    private static let maxKept = 2000
    private static let every: TimeInterval = 60
    private static let slowMs = 1000.0

    private var file: URL {
        let dir = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        return dir.appendingPathComponent("metrics-pending.json")
    }

    /// Once, at launch: the saved events, MetricKit, and the hub client's failure hook.
    func start() {
        guard !started else { return }
        started = true
        if let data = try? Data(contentsOf: file), let saved = try? JSONDecoder().decode([Event].self, from: data) {
            pending = saved
        }
        MXMetricManager.shared.add(self)
        HubClient.onCall = { path, ms, code in
            Task { @MainActor in AppMetrics.shared.hubCall(path, ms: ms, code: code) }
        }
        add(Event(t: Self.now(), kind: "start", name: "app", ms: Self.sinceProcessStart()))
    }

    func becameActive() {
        start()
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: Self.every, repeats: true) { _ in
            Task { @MainActor in await AppMetrics.shared.flush() }
        }
        Task { await flush() }
    }

    func wentToBackground() {
        timer?.invalidate(); timer = nil
        save()
        let id = UIApplication.shared.beginBackgroundTask(withName: "metrics")
        Task {
            await flush()
            UIApplication.shared.endBackgroundTask(id)
        }
    }

    /// A tab or screen came up. `name` is a kind of screen, never an id.
    func screen(_ name: String) {
        let clean = String(name.prefix { $0 != "(" }).prefix(60)
        guard !clean.isEmpty, clean != lastScreen else { return }
        lastScreen = String(clean)
        add(Event(t: Self.now(), kind: "screen", name: String(clean)))
    }

    /// Something this person used, for the hub's use log (hub/uselog.py): `key` is `kind:id` ("room:kitchen",
    /// "card:left_on"), `ev` is press, shown or dismiss. Unlike the rest of this file it names which thing, and
    /// the hub keeps it as the person's own (never in the app metrics).
    func use(_ key: String, _ ev: String = "press", label: String? = nil) {
        guard key.contains(":"), key.count <= 100 else { return }
        if ev == "shown" {
            // Once per thing per half hour: Home redrawing doesn't make a card "shown" again.
            let now = Date()
            if let last = lastShown[key], now.timeIntervalSince(last) < 1800 { return }
            lastShown[key] = now
        }
        var attrs = ["ev": ev]
        if let label, !label.isEmpty { attrs["label"] = String(label.prefix(60)) }
        add(Event(t: Self.now(), kind: "use", name: String(key.prefix(100)), attrs: attrs))
    }

    func action(_ name: String) { add(Event(t: Self.now(), kind: "action", name: String(name.prefix(60)))) }

    func error(_ name: String, code: String? = nil, message: String? = nil) {
        add(Event(t: Self.now(), kind: "error", name: String(name.prefix(60)), ok: false, code: code,
                  msg: message.map { String($0.prefix(200)) }))
    }

    /// Every hub call's outcome. Kept only when it failed or took over a second, by its route shape.
    private func hubCall(_ path: String, ms: Double, code: Int) {
        let failed = code == 0 || code >= 500
        guard failed || ms >= Self.slowMs else { return }
        let route = Self.shape(path)
        if failed {
            add(Event(t: Self.now(), kind: "error", name: "hub:" + route, ms: ms, ok: false,
                      code: code == 0 ? "unreachable" : "http_\(code)"))
        } else {
            add(Event(t: Self.now(), kind: "timing", name: "hub:" + route, ms: ms, ok: true))
        }
    }

    /// `/v1/tvs/tv_ab12/state` -> `/v1/tvs/{id}/state`: ids and codes never leave the phone.
    nonisolated static func shape(_ path: String) -> String {
        let bare = path.split(separator: "?", omittingEmptySubsequences: false).first ?? ""
        let parts = bare.split(separator: "/").map { seg -> String in
            let s = String(seg)
            // `v1`, `v2`: the API version is part of the route, not an id.
            let version = (2...3).contains(s.count) && s.first == "v" && s.dropFirst().allSatisfy(\.isNumber)
            let idLike = !version && (s.count > 16 || s.contains(where: \.isNumber) || s.contains(".") || s.contains("_"))
            return idLike ? "{id}" : s
        }
        return String(("/" + parts.joined(separator: "/")).prefix(70))
    }

    private func add(_ e: Event) {
        pending.append(e)
        if pending.count > Self.maxKept { pending.removeFirst(pending.count - Self.maxKept) }
    }

    private func save() {
        if let data = try? JSONEncoder().encode(pending) { try? data.write(to: file, options: .atomic) }
    }

    func flush() async {
        guard !sending, !pending.isEmpty, AppSettings.deviceID != nil else { return }
        sending = true
        defer { sending = false }
        let batch = Array(pending.prefix(500))
        let info = Bundle.main.infoDictionary ?? [:]
        var events: [[String: Any]] = []
        for e in batch {
            guard let data = try? JSONEncoder().encode(e),
                  let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { continue }
            events.append(obj)
        }
        let body: [String: Any] = [
            "app": "house-ios", "version": info["CFBundleShortVersionString"] as? String ?? "",
            "build": info["CFBundleVersion"] as? String ?? "", "os": "iOS \(UIDevice.current.systemVersion)",
            "model": UIDevice.current.userInterfaceIdiom == .pad ? "iPad" : "iPhone", "session": session,
            "events": events,
        ]
        do {
            let _: Empty = try await HubClient.shared.call("POST", "/v1/metrics", body: body)
            pending.removeFirst(min(batch.count, pending.count))
            save()
        } catch {
            save()  // kept for the next try
        }
    }

    nonisolated static func now() -> Int64 { Int64(Date().timeIntervalSince1970 * 1000) }

    /// Milliseconds since the process started (the kernel's start time), so the first screen's wait is real.
    nonisolated static func sinceProcessStart() -> Double? {
        var info = kinfo_proc()
        var size = MemoryLayout<kinfo_proc>.stride
        var mib: [Int32] = [CTL_KERN, KERN_PROC, KERN_PROC_PID, getpid()]
        guard sysctl(&mib, 4, &info, &size, nil, 0) == 0 else { return nil }
        let tv = info.kp_proc.p_starttime
        let start = Double(tv.tv_sec) + Double(tv.tv_usec) / 1_000_000
        let ms = (Date().timeIntervalSince1970 - start) * 1000
        return ms > 0 && ms < 120_000 ? ms : nil
    }
}

extension AppMetrics: MXMetricManagerSubscriber {
    /// Crashes and hangs, delivered by the system on a later start.
    nonisolated func didReceive(_ payloads: [MXDiagnosticPayload]) {
        var found: [Event] = []
        for p in payloads {
            let t = Int64(p.timeStampEnd.timeIntervalSince1970 * 1000)
            for c in p.crashDiagnostics ?? [] {
                let code = [c.exceptionType.map { "exception \($0)" }, c.signal.map { "signal \($0)" }]
                    .compactMap { $0 }.joined(separator: " ")
                found.append(Event(t: t, kind: "crash", name: "app", ok: false, code: code.isEmpty ? nil : code,
                                   msg: c.terminationReason.map { String($0.prefix(200)) },
                                   stack: Self.stack(c.callStackTree)))
            }
            for h in p.hangDiagnostics ?? [] {
                let secs = h.hangDuration.converted(to: .seconds).value
                found.append(Event(t: t, kind: "anr", name: "main", ms: secs * 1000, ok: false,
                                   msg: "Hung \(Int(secs)) s", stack: Self.stack(h.callStackTree)))
            }
        }
        guard !found.isEmpty else { return }
        Task { @MainActor in
            for e in found { AppMetrics.shared.add(e) }
            AppMetrics.shared.save()
            await AppMetrics.shared.flush()
        }
    }

    nonisolated func didReceive(_ payloads: [MXMetricPayload]) {}

    /// The call stack tree as text, cut short; the hub groups by its first frame of ours.
    nonisolated private static func stack(_ tree: MXCallStackTree) -> String {
        String(String(decoding: tree.jsonRepresentation(), as: UTF8.self).prefix(7000))
    }
}
