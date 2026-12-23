import ActivityKit
import Foundation

/// Hands the hub this phone's tokens for the one House moment card (hub/lockscreen.py). The hub decides what the
/// Lock Screen shows; the phone only makes sure a stray second card never sticks around.
@MainActor
final class HouseMomentLive {
    static let shared = HouseMomentLive()
    private var observing = false
    private static let key = "houseMomentStartToken"

    func observe() {
        guard !observing else { return }
        observing = true
        Task {
            for await data in Activity<HouseMomentAttributes>.pushToStartTokenUpdates {
                let tok = data.map { String(format: "%02x", $0) }.joined()
                AppSettings.defaults.set(tok, forKey: Self.key)
                await send(["lock_start_token": tok])
            }
        }
        Task {
            for await activity in Activity<HouseMomentAttributes>.activityUpdates {
                await keepOne(newest: activity)
                Task {
                    for await data in activity.pushTokenUpdates {
                        let tok = data.map { String(format: "%02x", $0) }.joined()
                        await send(["lock_activity_token": tok, "activity_id": activity.id])
                    }
                }
            }
        }
    }

    /// One card at a time: an older one (a start whose token never reached the hub) ends when a new one starts.
    private func keepOne(newest: Activity<HouseMomentAttributes>) async {
        for a in Activity<HouseMomentAttributes>.activities where a.id != newest.id {
            await a.end(nil, dismissalPolicy: .immediate)
        }
    }

    /// On launch: the hub may have dropped a dead token, or the phone was re-enrolled.
    func sync() {
        observe()
        if let tok = AppSettings.defaults.string(forKey: Self.key) { Task { await send(["lock_start_token": tok]) } }
    }

    private func send(_ body: [String: Any]) async {
        guard AppSettings.deviceID != nil else { return }
        var body = body
        body["env"] = PushRegistration.apsEnvironment
        await hubQuiet("house moment token") { try await HubClient.shared.send("/v1/devices/live-activity", body) }
    }
}
