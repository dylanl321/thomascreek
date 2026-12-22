import SwiftUI

/// Follow my teams: pick teams (or a whole racing series), see their games with the house channel, Watch on a TV.
/// The hub keeps what a person follows (`sport.teams`), sends one alert as a game starts and hides scores for
/// someone who asks. Nothing is followed until the person picks.
struct MyTeamsView: View {
    @State private var mine: MySport?
    @State private var leagues: [SportLeagues.League] = []
    @State private var failed: String?
    @State private var play: TVPlayRequest?

    private var settings: SettingsStore { SettingsStore.shared }
    private var following: [String] { settings.current.strings(SportKey.teams) }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if let failed { EmptyCard(symbol: "exclamationmark.triangle", title: "Sport didn't load", detail: failed) }
                games
                teams
                switches
                SectionHeader("Add a team")
                if leagues.isEmpty && failed == nil { LoadingCard() }
                VStack(spacing: 0) {
                    ForEach(leagues) { league in
                        NavigationLink { LeagueTeamsView(league: league) } label: {
                            HStack {
                                Text(league.name).foregroundStyle(Theme.fg)
                                Spacer()
                                if league.whole == true { Text("Whole series").font(.caption).foregroundStyle(Theme.dim) }
                                Image(systemName: "chevron.right").font(.caption).foregroundStyle(Theme.dim)
                            }
                            .padding(.vertical, 12)
                        }
                        .buttonStyle(.plain)
                        if league.id != leagues.last?.id { Divider().overlay(Theme.line) }
                    }
                }
                .padding(.horizontal, 14)
                .background(Theme.card, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
            }
            .padding(16)
        }
        .background(Backdrop())
        .navigationTitle("My teams")
        .task { await load() }
        .refreshable { await load() }
        .onChange(of: following) { _, _ in Task { await loadMine() } }
        .sheet(item: $play) { PlayOnTVSheet(request: $0) }
    }

    @ViewBuilder private var games: some View {
        if let list = mine?.games, !list.isEmpty {
            SectionHeader("Your games", live: list.contains { $0.state == "live" })
            ForEach(list) { game in
                SportGameCard(game: game) {
                    if let key = game.watch { play = TVPlayRequest(title: game.headline, channelKey: key) }
                }
            }
        }
    }

    @ViewBuilder private var teams: some View {
        SectionHeader("Following")
        if following.isEmpty {
            EmptyCard(symbol: "sportscourt", title: "No teams yet",
                      detail: "Pick the teams you follow below. You'll get one alert as their game starts, with a button to put it on a TV.")
        } else {
            let named = Dictionary((mine?.teams ?? []).map { ($0.id, $0) }, uniquingKeysWith: { a, _ in a })
            VStack(spacing: 0) {
                ForEach(following, id: \.self) { id in
                    let team = named[id]
                    HStack(spacing: 12) {
                        TeamBadge(team: team, fallback: id)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(team?.name ?? id).foregroundStyle(Theme.fg)
                            Text(team?.league ?? String(id.split(separator: "|").first ?? "")).font(.caption).foregroundStyle(Theme.dim)
                        }
                        Spacer()
                        Button { unfollow(id) } label: { Image(systemName: "minus.circle.fill").foregroundStyle(Theme.dim) }
                            .buttonStyle(.plain)
                            .accessibilityLabel("Stop following \(team?.name ?? id)")
                    }
                    .padding(.vertical, 10)
                    if id != following.last { Divider().overlay(Theme.line) }
                }
            }
            .padding(.horizontal, 14)
            .background(Theme.card, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        }
    }

    private var switches: some View {
        VStack(spacing: 0) {
            Toggle(isOn: Binding(get: { settings.current.bool(SportKey.push, true) }, set: { settings.set(SportKey.push, $0) })) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Alert me when a game starts")
                    Text("One alert per game, with the channel").font(.caption).foregroundStyle(Theme.dim)
                }
            }
            .padding(.vertical, 10)
            Divider().overlay(Theme.line)
            Toggle(isOn: Binding(get: { settings.current.bool(SportKey.hideScores, false) }, set: { settings.set(SportKey.hideScores, $0) })) {
                VStack(alignment: .leading, spacing: 2) {
                    Text("Hide scores")
                    Text("For when you'll watch it later. Applies on your phone and TVs").font(.caption).foregroundStyle(Theme.dim)
                }
            }
            .padding(.vertical, 10)
        }
        .tint(Theme.accent)
        .padding(.horizontal, 14)
        .background(Theme.card, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
    }

    private func unfollow(_ id: String) {
        settings.set(SportKey.teams, following.filter { $0 != id })
    }

    private func load() async {
        do {
            let lists = try await HubClient.shared.get("/v1/sport/teams", as: SportLeagues.self)
            leagues = lists.leagues
            failed = nil
        } catch { failed = error.localizedDescription }
        await loadMine()
    }

    private func loadMine() async {
        do { mine = try await HubClient.shared.get("/v1/sport/mine", as: MySport.self) }
        catch { if mine == nil { failed = error.localizedDescription } }
    }
}

/// One league's teams with a checkmark on the ones followed. A racing series is one row: the whole series.
struct LeagueTeamsView: View {
    let league: SportLeagues.League
    @State private var teams: [SportTeam]?
    @State private var failed: String?
    @State private var search = ""

    private var settings: SettingsStore { SettingsStore.shared }
    private var following: [String] { settings.current.strings(SportKey.teams) }
    private var shown: [SportTeam] {
        let all = teams ?? []
        let q = search.trimmingCharacters(in: .whitespaces)
        return q.isEmpty ? all : all.filter { $0.name.localizedCaseInsensitiveContains(q) || ($0.abbr ?? "").localizedCaseInsensitiveContains(q) }
    }

    var body: some View {
        List {
            if let failed {
                Text(failed).foregroundStyle(Theme.dim)
                Button("Try again") { Task { await load() } }
            } else if teams == nil {
                ProgressView().frame(maxWidth: .infinity)
            }
            ForEach(shown) { team in
                Button { toggle(team.id) } label: {
                    HStack(spacing: 12) {
                        TeamBadge(team: team, fallback: team.id)
                        Text(team.name).foregroundStyle(Theme.fg)
                        Spacer()
                        if following.contains(team.id) { Image(systemName: "checkmark").foregroundStyle(Theme.accent) }
                    }
                }
            }
        }
        .navigationTitle(league.name)
        .searchable(text: $search, prompt: "Find a team")
        .task { await load() }
    }

    private func toggle(_ id: String) {
        var list = following
        if let i = list.firstIndex(of: id) { list.remove(at: i) } else { list.append(id) }
        settings.set(SportKey.teams, list)
    }

    private func load() async {
        do {
            teams = try await HubClient.shared.get("/v1/sport/teams", ["league": league.name], as: SportTeamList.self).teams
            failed = nil
        } catch { failed = error.localizedDescription }
    }
}

/// A game of a followed team: who, when, the channel, and Watch on a TV. Scores only when the hub sent them.
struct SportGameCard: View {
    let game: SportGame
    var watch: () -> Void

    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 6) {
                    if game.state == "live" {
                        Text("LIVE").font(.caption2.weight(.bold)).padding(.horizontal, 5).padding(.vertical, 1)
                            .background(.red, in: Capsule()).foregroundStyle(.white)
                    }
                    Text(game.league).font(.caption).foregroundStyle(Theme.dim)
                }
                Text(game.headline).font(.body.weight(.semibold)).foregroundStyle(Theme.fg)
                if let score { Text(score).font(.subheadline.monospacedDigit()).foregroundStyle(Theme.fg) }
                Text(line).font(.caption).foregroundStyle(Theme.dim).lineLimit(2)
            }
            Spacer()
            if game.watch != nil && game.state != "final" {
                Button(action: watch) { Label("Watch", systemImage: "play.tv.fill") }
                    .buttonStyle(.borderedProminent).tint(Theme.accent)
            }
        }
        .card()
    }

    private var score: String? {
        guard game.scoresHidden != true, game.state != "upcoming",
              let home = game.home, let away = game.away, let h = home.score, let a = away.score else { return nil }
        return "\(away.abbr ?? away.short ?? away.name) \(a) · \(home.abbr ?? home.short ?? home.name) \(h)"
    }

    private var line: String {
        var parts: [String] = []
        if game.state == "upcoming", let start = game.start {
            parts.append(Date(timeIntervalSince1970: start).formatted(.dateTime.weekday(.abbreviated).hour().minute()))
        } else if let detail = game.detail, !detail.isEmpty {
            parts.append(detail)
        }
        if let channel = game.channels?.first?.name { parts.append("on \(channel)") }
        else if let elsewhere = game.broadcasts?.first { parts.append("on \(elsewhere), not a house channel") }
        return parts.joined(separator: " ")
    }
}

/// The team's letters on its own color. Logos would mean the phone calling ESPN, which only the hub does.
struct TeamBadge: View {
    let team: SportTeam?
    let fallback: String

    var body: some View {
        let letters = team?.abbr.flatMap { $0.isEmpty ? nil : $0 } ?? String((team?.name ?? fallback).prefix(2)).uppercased()
        Text(letters.prefix(4))
            .font(.caption.weight(.bold)).foregroundStyle(.white)
            .frame(width: 40, height: 40)
            .background(color, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
    }

    private var color: Color {
        guard let hex = team?.color, hex.count == 6, let v = UInt32(hex, radix: 16) else { return Theme.accent }
        return Color(red: Double((v >> 16) & 0xFF) / 255, green: Double((v >> 8) & 0xFF) / 255, blue: Double(v & 0xFF) / 255)
    }
}

/// The hub's setting keys for following teams (server/hub/settings.py).
enum SportKey {
    static let teams = "sport.teams"
    static let hideScores = "sport.hide_scores"
    static let push = "sport.game_push"
}
