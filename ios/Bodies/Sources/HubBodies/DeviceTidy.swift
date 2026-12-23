import Foundation

// MARK: - Plain device names (hub/devnames.py)

/// `GET /v1/devices/tidy`, and the answer to `POST /v1/devices/tidy/{refresh,accept,dismiss,undo}`. Admins only.
/// The hub suggests a plain name for each device named after a model number ("NTZ100487Q Lower Oven" -> "Lower oven");
/// nothing is renamed until an admin approves. An approved name is written into Home Assistant, so every screen uses it.
struct DeviceTidyPage: Codable, Hashable {
    var rows: [Row]
    var done: [Done]
    var message: String?
    var renamed: [String]?
    var failed: [Failure]?

    struct Row: Codable, Hashable, Identifiable {
        var id: String
        var current: String?
        var suggested: String
        var why: String?
        /// "ai" or "rules"
        var source: String?
        var room: String?
        var kind: String?
    }

    struct Done: Codable, Hashable, Identifiable {
        var id: String
        var old: String?
        var new: String?
        var at: Double?
    }

    struct Failure: Codable, Hashable {
        var id: String
        var reason: String
    }
}
