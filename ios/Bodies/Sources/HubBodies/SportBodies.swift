import Foundation

// Follow my teams (server/hub/sportfollow.py). What a person follows is the `sport.teams` setting
// ("NFL|23", or "Formula 1|*" for a whole series); these are the bodies of the picker and "Your games".

/// `GET /v1/sport/teams`: the leagues to pick from (`whole` ones are followed as a series) and what this person follows.
struct SportLeagues: Codable, Hashable {
    var leagues: [League]
    var following: [SportTeam]
    var hideScores: Bool?
    var gamePush: Bool?

    struct League: Codable, Hashable, Identifiable {
        var name: String
        var sport: String?
        var whole: Bool?
        var id: String { name }
    }
}

/// A team (or a whole series) to follow. `id` is what goes in `sport.teams`.
struct SportTeam: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var short: String?
    var abbr: String?
    /// Hex without "#", as ESPN gives it.
    var color: String?
    var league: String?
    var following: Bool?
}

/// `GET /v1/sport/teams?league=NFL`: that league's teams, A to Z.
struct SportTeamList: Codable, Hashable {
    var league: String
    var whole: Bool?
    var teams: [SportTeam]
}

/// `GET /v1/sport/mine`: this person's teams and their games on now or soon, with the house channel to watch.
struct MySport: Codable, Hashable {
    var teams: [SportTeam]
    var hideScores: Bool?
    var gamePush: Bool?
    var games: [SportGame]
}

/// One game, race session, fight or round, as the hub matched it to the house's channels.
struct SportGame: Codable, Hashable, Identifiable {
    var id: String
    var league: String
    var kind: String?
    /// Unix seconds.
    var start: Double?
    /// live, upcoming or final.
    var state: String
    var detail: String?
    var title: String?
    var note: String?
    var home: Side?
    var away: Side?
    var broadcasts: [String]?
    var channels: [Channel]?
    /// The channel key to play: the hub's pick.
    var watch: String?
    var mine: Bool?
    /// The person hides scores: the hub sent none.
    var scoresHidden: Bool?

    struct Side: Codable, Hashable {
        var id: String?
        var name: String
        var short: String?
        var abbr: String?
        var score: String?
        var record: String?
    }

    struct Channel: Codable, Hashable {
        var key: String
        var name: String?
    }

    /// "Bengals at Steelers", or "Formula 1 Race".
    var headline: String {
        if let home, let away { return "\(away.short ?? away.name) at \(home.short ?? home.name)" }
        if let note, !note.isEmpty { return "\(league) \(note)" }
        return title ?? league
    }
}
