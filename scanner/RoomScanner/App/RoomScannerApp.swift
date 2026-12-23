import SwiftUI

@main
struct RoomScannerApp: App {
    @StateObject private var library = RoomLibrary()
    @StateObject private var hub = HubSync()

    var body: some Scene {
        WindowGroup {
            HomeView()
                .environmentObject(library)
                .environmentObject(hub)
                // A scan that was just saved goes to the hub without a tap (HubSync.autoSend).
                .onReceive(library.$scans) { hub.sendNew($0) }
        }
    }
}
