import UIKit

/// Watching on this iPhone happens in TCTV, the house's media app (Dylan, Dec 22 2026): the house app keeps Play on
/// a TV, the remote, Move to and the guide, and "Watch here" hands the title to TCTV with `tctv://play?…`. TCTV has
/// the better player (VLC for streams Apple's player refuses, picture and sound kept in step) and the person's
/// queue, Skip and Up next, so the house app no longer carries a second copy of them.
///
/// The link carries only ids the hub gave both apps (a channel key, `vod:`/`ep:` ids, a Plex rating key) and the
/// title to show while TCTV loads. TCTV signs in on its own; the hub still decides what this person may play.
enum TCTVHandoff {
    /// Nil for what only a TV can play (Start over from the guide).
    static func link(for r: TVPlayRequest) -> URL? {
        var kind: String
        var item: String?
        var series: String?
        if let plex = r.plexId, r.movieId?.hasPrefix("vod:thomas-creek:") != true {
            kind = "plex"; item = plex
        } else {
            switch r.kind {
            case "movie": kind = "movie"; item = r.movieId
            case "episode": kind = "episode"; item = r.episodeId; series = r.seriesId
            case "live": kind = "live"; item = r.channelKey
            default: return nil
            }
        }
        guard let item, !item.isEmpty else { return nil }
        var c = URLComponents()
        c.scheme = "tctv"
        c.host = "play"
        c.queryItems = [URLQueryItem(name: "kind", value: kind), URLQueryItem(name: "item", value: item),
                        URLQueryItem(name: "title", value: r.title)]
        if let series, !series.isEmpty { c.queryItems?.append(URLQueryItem(name: "series", value: series)) }
        return c.url
    }

    static func canWatchHere(_ r: TVPlayRequest) -> Bool { link(for: r) != nil }

    /// Opens the title in TCTV; says what to do when TCTV isn't on this iPhone. True when TCTV opened.
    @MainActor @discardableResult
    static func open(_ r: TVPlayRequest, store: HomeStore) async -> Bool {
        guard let url = link(for: r) else {
            store.show("That only plays on a TV", r.title, isError: true)
            return false
        }
        if await UIApplication.shared.open(url) { return true }
        store.show("TCTV isn't on this iPhone yet", "Install it from TestFlight, then tap again.", isError: true)
        return false
    }
}
