import SwiftUI
import CoreSpotlight

@main
struct ThomasCreekApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) var delegate
    @State private var store = HomeStore.shared
    @State private var router = Router.shared
    @State private var pairing = TVPairingCenter.shared
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(store)
                .environment(router)
                .environment(pairing)
                .tint(Theme.accent)
                .onChange(of: phase, initial: true) { _, p in
                    if p == .active {
                        AppMetrics.shared.becameActive()   // usage, errors and crashes to the hub (POST /v1/metrics)
                        store.becameActive()
                        PresenceMonitor.shared.start()   // where the phone is now, for who's home
                        Task { await NotificationTidy.sweep(); await DoorbellLive.shared.tidy() }
                    }
                    else if p == .background { store.wentToBackground(); AppMetrics.shared.wentToBackground() }
                }
                .onOpenURL { router.openFromOutside($0) }
                // Spotlight: a tapped result is its deep link; "Search in app" brings the words along.
                .onContinueUserActivity(CSSearchableItemActionType) { a in
                    if let id = a.userInfo?[CSSearchableItemActivityIdentifier] as? String, let url = URL(string: id) { router.openFromOutside(url) }
                }
                .onContinueUserActivity(CSQueryContinuationActionType) { a in
                    router.startSearch(a.userInfo?[CSSearchQueryString] as? String)
                }
        }
    }
}
