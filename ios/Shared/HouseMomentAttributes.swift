import ActivityKit
import Foundation

/// The one House moment card on the Lock Screen (hub/lockscreen.py): an oven timer, the laundry, a package, a
/// bedtime, a weather warning, a leak. The hub starts it by push and changes it in place when something more
/// important comes along, so a phone holds one card, not a stack. Names match the JSON keys the hub sends.
struct HouseMomentAttributes: ActivityAttributes {
    public struct ContentState: Codable, Hashable {
        var kind: String
        var title: String
        var detail: String?
        /// An SF Symbol name.
        var symbol: String
        /// bad | warn | good | info | night
        var tint: String
        /// safety | act | soon | fyi | ambient
        var urgency: String
        /// A countdown (oven timer, laundry, bedtime), in Unix seconds.
        var endsAtUnix: Double?
        var ref: String?
        var sinceUnix: Double

        var endsAt: Date? { endsAtUnix.map { Date(timeIntervalSince1970: $0) } }
        var url: URL? { ref.flatMap(URL.init(string:)) }
        var urgent: Bool { urgency == "safety" || urgency == "act" }
    }
    var house: String
}
