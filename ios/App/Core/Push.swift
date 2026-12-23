import UIKit
import UserNotifications
import TVPhone

final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    func application(_ application: UIApplication, didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        NotificationActions.register()
        Task { @MainActor in LiveActivities.shared.observe() }   // also runs when iOS wakes the app for Live Activity tokens
        Task { @MainActor in
            DoorbellLive.shared.sync()
            NowPlayingLive.shared.sync()
            HouseMomentLive.shared.sync()
            PresenceMonitor.shared.start()   // arrive/leave events relaunch the app in the background
            WatchBridge.shared.activate()
        }
        application.registerForRemoteNotifications()
        SendsSync.registerBackgroundRefresh()
        return true
    }

    /// The hub's silent push: something was sent to this device (or taken off it).
    func application(_ application: UIApplication, didReceiveRemoteNotification userInfo: [AnyHashable: Any]) async -> UIBackgroundFetchResult {
        if userInfo["clear"] != nil {
            // The hub's "these alerts are over" push: take expired door and camera alerts off the Lock Screen,
            // and any whose group it names (answered, closed, left, or opened on another device).
            let groups = userInfo["clear_groups"] as? [String] ?? []
            await NotificationTidy.remove(groups: groups)
            await NotificationTidy.sweep()
            if groups.contains("doorbell") { await DoorbellLive.shared.endAll() } else { await DoorbellLive.shared.tidy() }
            return .newData
        }
        guard userInfo["cat"] as? String == "sends" else { return .noData }
        return await SendsSync.shared.handlePush()
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        let hex = deviceToken.map { String(format: "%02x", $0) }.joined()
        Task { @MainActor in
            PushRegistration.shared.token = hex
            PushRegistration.shared.send()
        }
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {}

    /// iOS finished (or needs us to finish) film downloads while the app was closed.
    func application(_ application: UIApplication, handleEventsForBackgroundURLSession identifier: String,
                     completionHandler: @escaping () -> Void) {
        guard identifier == Downloads.sessionID else { completionHandler(); return }
        Task { @MainActor in
            Downloads.shared.backgroundDone = completionHandler
            Downloads.shared.resume()
        }
    }

    // Show alerts while the app is open too.
    func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification) async -> UNNotificationPresentationOptions {
        await HomeStore.shared.loadInbox()
        let content = notification.request.content
        // While the app is open the banner is the one surface, with the room already chosen.
        // If the list doesn't answer, keep the system notification so the tap isn't lost.
        if TVPairPush.isPairing(title: content.title, userInfo: content.userInfo) {
            await TVPairingCenter.shared.refresh()
            let showing = await MainActor.run { !TVPairingCenter.shared.asks.isEmpty }
            if showing { return [] }
        }
        return [.banner, .sound, .list]
    }

    // Tapped a notification or one of its buttons.
    func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse) async {
        let info = response.notification.request.content.userInfo
        let cat = info["cat"] as? String
        let inboxID = info["inbox_id"] as? String
        let title = response.notification.request.content.title
        if let cat, info["group"] == nil, response.actionIdentifier != UNNotificationDismissActionIdentifier {
            // Opened: the house learns which notices this person reads (hub/uselog.py). A grouped alert is
            // learned by the hub from /v1/alerts/seen below.
            await MainActor.run { AppMetrics.shared.use("notify:\(cat)") }
        }
        if let inboxID, info["group"] is String {
            // Seen here: the hub takes the same alert off this person's other phones and iPads.
            Task { await hubQuiet("alert seen") { try await HubClient.shared.send("/v1/alerts/seen", ["inbox_id": inboxID]) } }
        }
        if TVPairPush.isPairing(title: title, userInfo: info) {
            switch response.actionIdentifier {
            case TVPairPush.approve:
                if let id = TVPairPush.pairID(userInfo: info) { await TVPairingCenter.shared.approve(pairID: id) }
                else { await TVPairingCenter.shared.refresh() }
            case TVPairPush.notNow:
                if let id = TVPairPush.pairID(userInfo: info) { await TVPairingCenter.shared.notNow(pairID: id) }
            default:
                await MainActor.run { Router.shared.show(.home) }
                await TVPairingCenter.shared.refresh()
            }
            return
        }
        do {
            switch response.actionIdentifier {
            // Holiday lights (unchanged from the Christmas Lights app)
            case NotificationActions.skip: try await LightsAPI.skipTonight(true)
            case NotificationActions.calm: _ = try await LightsAPI.look(.calm)
            case NotificationActions.next: _ = try await LightsAPI.next()
            case NotificationActions.start: _ = try await LightsAPI.start()
            case NotificationActions.off: _ = try await LightsAPI.look(.off)
            // House: approve or deny a child's request straight from the alert
            case NotificationActions.approve, NotificationActions.deny:
                if let inboxID {
                    let approve = response.actionIdentifier == NotificationActions.approve
                    try await HubClient.shared.send("/v1/inbox/\(inboxID)/act", ["action": approve ? "approve" : "deny"],
                                                    confirm: approve ? "Approve: \(response.notification.request.content.title)" : nil)
                }
            case NotificationActions.ovenTimer, NotificationActions.ovenOff:
                if let inboxID {
                    try await HubClient.shared.send("/v1/inbox/\(inboxID)/act",
                                                    ["action": response.actionIdentifier == NotificationActions.ovenOff ? "off" : "timer"])
                }
            // A followed team's game started: put it on the TV this person uses most (the hub picks the channel).
            case NotificationActions.watchGame:
                if let inboxID {
                    do {
                        try await HubClient.shared.send("/v1/inbox/\(inboxID)/act", ["action": "watch"])
                    } catch {
                        // No TV to pick for them, or it was busy: open My teams, where Watch asks which TV.
                        await MainActor.run { Router.shared.open(URL(string: "thomascreek://sport")!) }
                    }
                }
            case NotificationActions.wrongDetection:
                if let id = info["event_id"] as? String {
                    try await HubClient.shared.send("/v1/cameras/events/\(id)/wrong")
                }
            case NotificationActions.view where response.notification.request.content.categoryIdentifier == "NEW_DEVICE":
                await MainActor.run { Router.shared.show(.systems, .people) }
            default:
                await MainActor.run {
                    if let ref = info["ref"] as? String, let url = URL(string: ref) { Router.shared.open(url) }
                    else { Router.shared.openCategory(cat) }
                }
            }
        } catch {
            let c = UNMutableNotificationContent()
            c.title = "Thomas Creek"; c.body = "That didn't go through: \(error.localizedDescription)"
            try? await UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: UUID().uuidString, content: c, trigger: nil))
        }
    }
}

/// Buttons on alerts. Category ids match the hub's push sender (cat.upper()).
enum NotificationActions {
    static let skip = "SKIP_TONIGHT", calm = "CALM_NOW", next = "NEXT_SCENE", start = "START_LOOP", off = "LIGHTS_OFF", open = "OPEN"
    static let approve = "APPROVE", deny = "DENY", view = "VIEW", live = "LIVE_VIEW", wrongDetection = "WRONG_DETECTION"
    static let ovenTimer = "OVEN_TIMER", ovenOff = "OVEN_OFF"
    static let watchGame = "WATCH_GAME"

    static func register() {
        let skipA = UNNotificationAction(identifier: skip, title: "Skip tonight", options: [.destructive], icon: .init(systemImageName: "moon.zzz"))
        let calmA = UNNotificationAction(identifier: calm, title: "Calm now", options: [], icon: .init(systemImageName: "moon.fill"))
        let nextA = UNNotificationAction(identifier: next, title: "Next scene", options: [], icon: .init(systemImageName: "forward.fill"))
        let startA = UNNotificationAction(identifier: start, title: "Start the loop", options: [], icon: .init(systemImageName: "play.fill"))
        let offA = UNNotificationAction(identifier: off, title: "Lights off", options: [.destructive], icon: .init(systemImageName: "power"))
        let openA = UNNotificationAction(identifier: open, title: "Open controllers", options: [.foreground], icon: .init(systemImageName: "cpu"))
        // Approving can need Face ID (more internet time is secure tier), so these open the app.
        let approveA = UNNotificationAction(identifier: approve, title: "Approve", options: [.foreground, .authenticationRequired], icon: .init(systemImageName: "checkmark"))
        let denyA = UNNotificationAction(identifier: deny, title: "Not now", options: [.authenticationRequired], icon: .init(systemImageName: "xmark"))
        let chooseA = UNNotificationAction(identifier: view, title: "Choose person", options: [.foreground], icon: .init(systemImageName: "person.crop.circle.badge.plus"))
        // Secure-tier things (garage, locks) open the app, where Face ID confirms the action.
        let viewA = UNNotificationAction(identifier: view, title: "Open", options: [.foreground], icon: .init(systemImageName: "arrow.up.forward.app"))
        let ovenTimerA = UNNotificationAction(identifier: ovenTimer, title: "Start timer", options: [], icon: .init(systemImageName: "timer"))
        let ovenOffA = UNNotificationAction(identifier: ovenOff, title: "Turn off", options: [.destructive, .authenticationRequired], icon: .init(systemImageName: "power"))
        let liveA = UNNotificationAction(identifier: live, title: "Live view", options: [.foreground], icon: .init(systemImageName: "video.fill"))
        // Opens the app so the TV starting is seen, and so a missing TV can be picked there.
        let watchGameA = UNNotificationAction(identifier: watchGame, title: "Watch on TV", options: [.foreground], icon: .init(systemImageName: "play.tv.fill"))
        func wrong(_ title: String) -> UNNotificationAction {
            UNNotificationAction(identifier: wrongDetection, title: title, options: [], icon: .init(systemImageName: "hand.thumbsdown"))
        }
        let cats: [UNNotificationCategory] = [
            .init(identifier: "SHOW", actions: [calmA, skipA, offA], intentIdentifiers: []),
            .init(identifier: "HEALTH", actions: [openA, startA], intentIdentifiers: []),
            .init(identifier: "CONTROL", actions: [calmA, offA], intentIdentifiers: []),
            .init(identifier: "SCENE", actions: [nextA], intentIdentifiers: []),
            .init(identifier: "RENDERS", actions: [], intentIdentifiers: []),
            .init(identifier: "MANAGER", actions: [openA], intentIdentifiers: []),
            .init(identifier: "WEATHER", actions: [skipA, calmA], intentIdentifiers: []),
            .init(identifier: "SUMMARY", actions: [], intentIdentifiers: []),
            .init(identifier: "APPROVAL", actions: [approveA, denyA], intentIdentifiers: []),
            .init(identifier: "REQUEST", actions: [approveA, denyA], intentIdentifiers: []),
            .init(identifier: "NEW_DEVICE", actions: [chooseA], intentIdentifiers: []),
            .init(identifier: "SECURE", actions: [viewA], intentIdentifiers: []),
            .init(identifier: "DEVICE", actions: [viewA], intentIdentifiers: []),
            // The doorbell: open the front door camera (the default tap does the same).
            .init(identifier: "DOORBELL", actions: [liveA], intentIdentifiers: []),
            // Ovens: "Upper oven is at 425°" (start the timer) and "still on" / "time's up" (turn off).
            .init(identifier: "OVEN", actions: [ovenTimerA, ovenOffA], intentIdentifiers: []),
            .init(identifier: "OVEN_ON", actions: [ovenOffA], intentIdentifiers: []),
            // A followed team's game is starting (server/hub/sportfollow.py).
            .init(identifier: "SPORT_GAME", actions: [watchGameA], intentIdentifiers: []),
            // Camera alerts: say the detection was wrong without opening the app.
            .init(identifier: "CAMERA_PERSON", actions: [liveA, wrong("Not a person")], intentIdentifiers: []),
            .init(identifier: "CAMERA_CAR", actions: [liveA, wrong("Not a car")], intentIdentifiers: []),
            .init(identifier: "CAMERA_ANIMAL", actions: [liveA, wrong("Not an animal")], intentIdentifiers: []),
            .init(identifier: "CAMERA_PACKAGE", actions: [liveA, wrong("Not a package")], intentIdentifiers: []),
            // A new TV. Approve uses the suggested room. Not now tells the hub no.
            .init(identifier: TVPairPush.category, actions: [
                UNNotificationAction(identifier: TVPairPush.approve, title: "Approve", options: [], icon: .init(systemImageName: "checkmark")),
                UNNotificationAction(identifier: TVPairPush.notNow, title: "Not now", options: [], icon: .init(systemImageName: "xmark")),
            ], intentIdentifiers: []),
        ]
        UNUserNotificationCenter.current().setNotificationCategories(Set(cats))
    }
}

/// Keeps the hub's record of this phone's push token and alert choices current.
@MainActor
final class PushRegistration {
    static let shared = PushRegistration()
    var token: String?
    var allowed: Bool?
    var categories: [Category] = []

    struct Category: Codable, Hashable, Identifiable { var id: String; var title: String; var detail: String; var `default`: Bool; var group: String? }
    private struct Reply: Decodable { var prefs: [String: Bool]?; var categories: [Category]? }

    func refresh() {
        Task {
            let c = UNUserNotificationCenter.current()
            var s = await c.notificationSettings()
            if s.authorizationStatus == .notDetermined {
                _ = try? await c.requestAuthorization(options: [.alert, .sound, .badge, .providesAppNotificationSettings])
                s = await c.notificationSettings()
            }
            allowed = s.authorizationStatus == .authorized || s.authorizationStatus == .provisional
            UIApplication.shared.registerForRemoteNotifications()
        }
    }

    func send() {
        guard let token, AppSettings.deviceID != nil else { return }
        Task {
            var body: [String: Any] = ["apns_token": token, "env": Self.apsEnvironment]
            if !AppSettings.prefs.isEmpty { body["prefs"] = AppSettings.prefs }
            if let r: Reply = await hubQuiet("push registration", { try await HubClient.shared.post("/v1/devices/push", body) }) {
                if let p = r.prefs { AppSettings.prefs = p }
                if let c = r.categories { categories = c }
            }
        }
    }

    func setPref(_ cat: String, _ on: Bool) {
        var p = AppSettings.prefs; p[cat] = on; AppSettings.prefs = p
        Task {
            do { try await HubClient.shared.send("/v1/devices/prefs", ["prefs": [cat: on]]) }
            catch { HomeStore.shared.failed("Couldn't save that alert choice", error) }
        }
    }

    /// "development" builds (run from Xcode) use Apple's sandbox push server; TestFlight uses production.
    nonisolated static var apsEnvironment: String {
        #if targetEnvironment(simulator)
        return "sandbox"   // simulator tokens only work with Apple's sandbox push server
        #else
        guard let url = Bundle.main.url(forResource: "embedded", withExtension: "mobileprovision"),
              let data = try? Data(contentsOf: url), let text = String(data: data, encoding: .isoLatin1) else { return "production" }
        guard let r = text.range(of: "<key>aps-environment</key>") else { return "production" }
        return text[r.upperBound...].prefix(80).contains("development") ? "sandbox" : "production"
        #endif
    }
}
