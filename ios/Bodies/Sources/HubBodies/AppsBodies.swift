import Foundation

/// `GET /v1/apps` (hub/apps.py): one hub-owned directory of every app, system and feature screen
/// this person may open, with live status lines, pinned items (`fav.app`) and most-used ordering.
struct AppsDirectory: Codable, Hashable {
    var pinned: [AppEntry]
    var frequent: [AppEntry]
    var groups: [AppGroup]
    /// For the dock on Home and "Jump to" in search, best first: pinned, then used most, then the hub's own start.
    var dock: [AppEntry]?
}

struct AppGroup: Codable, Hashable, Identifiable {
    var id: String
    var title: String
    var items: [AppEntry]
}

struct AppEntry: Codable, Hashable, Identifiable {
    var id: String
    var title: String
    /// What the screen shows right now ("2 open"), else what it is for.
    var detail: String
    /// What it is for, always: shown instead of `detail` when the list is an old one kept on the phone.
    var about: String?
    /// More words that find it ("thermostat" for Climate).
    var keywords: String?
    var symbol: String
    var url: String
    var group: String
    /// `"ok"`, `"on"`, `"warn"`, or `"off"`.
    var tone: String?
    var pinned: Bool
}
