import Foundation

// MARK: - Suggested routines and the daily digest (hub/routines.py, hub/digest.py)

/// `GET /v1/routines`, and the answer to accepting, turning down, pausing or removing one
/// (`POST /v1/routines/suggestions/{id}/accept|dismiss`, `PATCH|DELETE /v1/routines/{id}`). Grown-ups only.
/// The hub learns habits and words the offers; a suggestion never switches itself on.
struct RoutinesPage: Codable, Hashable {
    var routines: [Routine]
    var suggestions: [Routine]
    var neverIncludes: String?
    var enabled: Bool?
    var message: String?

    struct Routine: Codable, Hashable, Identifiable {
        var id: String
        var title: String
        var detail: String?
        var on: Bool
        var days: String
        var time: String
        /// "10:30 pm, every day"
        var when: String?
        var devices: [Device]
        var enabled: Bool?
        var acceptedBy: String?
        var acceptedByName: String?
        var acceptedAt: Double?
        var lastRun: String?
        var lastResult: String?
        var pausedReason: String?
        /// Suggestions only: on how many of how many days it happened.
        var seen: Int?
        var of: Int?
    }

    struct Device: Codable, Hashable {
        var entityId: String
        var name: String
    }
}

/// `GET /v1/digest` and `POST /v1/digest/settings`: this person's evening digest, their switches, and how many
/// quiet notices are waiting for the next roll-up push.
struct DigestPage: Codable, Hashable {
    var digest: Digest?
    var settings: Settings
    var waiting: Int?
    var time: String?
    var rollupTimes: [String]?

    struct Digest: Codable, Hashable {
        var day: String
        var title: String
        var detail: String?
        var items: [Row]
        var t: Double?
        var wordedBy: String?
    }

    struct Row: Codable, Hashable {
        var title: String
        var value: String
    }

    struct Settings: Codable, Hashable {
        var digest: Bool
        var digestPush: Bool
        var rollup: Bool
    }
}
