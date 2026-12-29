import Foundation

/// `GET /v1/apps` (hub/apps.py): one hub-owned directory of every app, system and feature screen
/// this person may open, with live status lines, pinned items (`fav.app`) and most-used ordering.
struct AppsDirectory: Codable, Hashable {
    var pinned: [AppEntry]
    var frequent: [AppEntry]
    var groups: [AppGroup]
}

struct AppGroup: Codable, Hashable, Identifiable {
    var id: String
    var title: String
    var items: [AppEntry]
}

struct AppEntry: Codable, Hashable, Identifiable {
    var id: String
    var title: String
    var detail: String
    var symbol: String
    var url: String
    var group: String
    /// `"ok"`, `"on"`, `"warn"`, or `"off"`.
    var tone: String?
    var pinned: Bool
}
