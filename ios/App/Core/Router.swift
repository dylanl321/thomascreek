import SwiftUI
import Observation

enum AppTab: String, Hashable {
    case home, house, media, family, apps, systems
    case myRoom, watch, chores          // children
    case space                          // guests
}

/// Every screen a deep link, notification or card can open.
enum Destination: Hashable {
    case room(String)
    /// Rooms shown as one place (the basement): their 3D views, then each room's controls.
    case roomGroup(String)
    /// The dollhouse page for a room that has a model. The existing room screen stays on `.room`.
    case dollhouse(String)
    case climate, climateHistory(String), doors, cameras, camera(String), cameraEvent(String), appliances, outdoor, workshop, printLibrary
    case holiday, holidayControllers, house3D
    case houseGuide(String)             // the house guide, kept on the phone; the page to open ("fix", "breakers" or "")
    case tree                           // the Christmas tree's lights (WLED, through the hub)
    case remote(String), houseRemote(String), music, watch, requests, pipeline, askMedia, mediaTitle(String), mediaRequest(String)
    case kidsIPads                      // what's on the kids' iPads; send them shows
    case tvSetup                        // find and add TVs and boxes for everyone's remote
    case tvDetail(String)               // one Thomas Creek TV: now playing, health, restart / update / open
    case tvFleet                        // Thomas Creek TV on every Android TV: install, update all, what each needs
    case tvGuide                        // live guide, series and movies, played on a house TV
    case tvSeries(String), tvMovie(String)
    case roomEdit(String), hiddenDevices  // admin: set up a room; devices hidden for everyone and clean-up
    case calendar, meals, recipe(String), shopping, chores, inventory
    case kitchen(String?), dinners, recipes
    case recipeSections, feasts, feast(String), shopBuilder([String])   // sections, holiday plans, one list for many meals
    case trips, trip(Int), tripDay(Int, String)
    case systems, storage, activity, people, kidNet, vpnPool, hubWeb, youtube
    case netActivity                      // grown-ups: the home network in plain words (hub/netsense.py)
    case houseBrain, brainRun(String)     // admin: the background AI's spend, jobs and run log
    case upkeep                           // admin: House upkeep (chores off Home, what the hub fixed by itself)
    case deviceNames                      // admin: approve plain names for devices (hub/devnames.py)
    case nasApps(String?), nasApp(String), nasLogs(String, String?), nasUpdates, nasSettings
    case today, leaving, intercom, guestPasses, bedtimes, kidRatings, feedback
    case myTeams                        // follow my teams: picker, their games, hide scores
    case weather, weatherAlert(String), weatherRadar, weatherOutlook
    /// Weather for one place: "home", "here" or "trip:<id>" (a trip's forecast).
    case weatherPlace(String)
    /// One device on its own page, and one person (the web of links: anything mentioned opens).
    case device(String), person(String)
    /// Previously buried Profile sub-screens, now deep-linkable and pinnable.
    case doorAlerts, channelHealth, tvBedtime, ambiance, alertSettings, routines, taste, learnedUse, homeSuggestions
}

@MainActor
@Observable
final class Router {
    static let shared = Router()

    var tab: AppTab = .home { didSet { AppMetrics.shared.screen("tab." + tab.rawValue) } }
    var paths: [AppTab: [Destination]] = [:] {
        // The screen that came up, by its kind only (`camera`, never which one).
        didSet {
            guard let top = paths[tab]?.last else { return }
            AppMetrics.shared.screen(String(describing: top))
            // A room opened (not one come back to with Back): the house learns which rooms this person uses.
            // Cameras are learned on the hub when a stream opens.
            if (paths[tab]?.count ?? 0) > (oldValue[tab]?.count ?? 0) {
                if case .room(let id) = top {
                    AppMetrics.shared.use("room:\(id)")
                }
                if let id = AppCatalog.id(for: top) {
                    AppMetrics.shared.use("app:\(id)", label: AppsStore.shared.title(for: id))
                }
            }
        }
    }
    var showInbox = false
    /// "Move to" from the Now playing Live Activity: the TV to move from (thomascreek://tvs/<id>/move).
    var moveFrom: MoveRequest?
    /// "Play" on a Home card (thomascreek://play?...): "Play on" with this iPhone and the TVs.
    var playRequest: TVPlayRequest?
    /// A WireGuard .conf handed to the app (Files or the Firewalla share sheet); admins add it to the hub's pool.
    var vpnImport: URL?
    var showProfile = false
    var showVPN = false
    /// Storage and downloads (from the offline strip).
    var showOffline = false
    var showSearch = false
    /// Words to put in the search box when it opens (Spotlight, Siri, thomascreek://search?q=).
    var searchQuery: String?
    /// Opens "Add from YouTube", prefilled with this link ("" for an empty box).
    var youtubeAdd: String?
    /// `thomascreek://tv/{code}` from the QR a TV shows while it waits to be approved.
    var tvApprove: String?
    /// `thomascreek://hubweb?next=/admin/...` (the "Needs you" card): open that hub web page in Safari, signed in.
    var hubWebNext: String?
    /// `thomascreek://hubweb?code=ABCDEFGH` (the QR code or the button on the hub's sign-in page): show who is asking.
    var hubWebCode: String?

    /// Ask Thomas Creek, the quick chat and voice panel.
    var showAssistant = false
    /// Reorder and hide Home sections, and arrange favorites.
    var showEditHome = false
    /// Dylan's "View as" picker.
    var showViewAs = false

    /// Open search, optionally with words already typed.
    func startSearch(_ q: String? = nil) {
        searchQuery = q
        showSearch = true
    }

    /// Hand a question from search to Ask Thomas Creek, once the search sheet has gone.
    func ask(_ q: String) {
        showSearch = false
        Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(450))
            showAssistant = true
            AssistantModel.shared.send(q, screen: screenName, place: screenKey)
        }
    }

    /// Where the person is, so "turn that off" can mean the thing on screen.
    var screenName: String {
        let top = paths[tab]?.last.map { " › \(String(describing: $0))" } ?? ""
        return tab.rawValue.capitalized + top
    }

    /// The same place as a short key for the hub, `tab/kind:id` (`house/room:living_room`), so Ask can name
    /// the thing on screen and offer chips for it.
    var screenKey: String {
        tab.rawValue + "/" + (paths[tab]?.last?.askKey ?? "")
    }

    func path(_ tab: AppTab) -> Binding<[Destination]> {
        Binding(get: { self.paths[tab] ?? [] }, set: { self.paths[tab] = $0 })
    }

    /// Push a screen on the current tab.
    func go(_ d: Destination) { paths[tab, default: []].append(d) }

    /// Switch tab (and optionally open a screen there). While following a link in place, the screen
    /// opens on top of the current one instead, so Back returns to where the person tapped.
    func show(_ t: AppTab, _ d: Destination? = nil) {
        // Systems lives under the universal Apps tab (and the top-bar wrench).
        if t == .systems {
            let tail = d.map { $0 == .systems ? [] : [$0] } ?? []
            stack(.apps, [.systems] + tail)
            return
        }
        if inPlace, let d { go(d); return }
        guard hasTab(t) else { land(d.map { [$0] } ?? []); return }
        tab = t
        if let d { paths[t] = [d] }
    }

    /// The Apps tab from its start: no screen on top, no chip or words left from last time.
    func showAllApps() {
        AppsStore.shared.showAll()
        guard hasTab(.apps) else { land([]); return }
        paths[.apps] = []
        tab = .apps
    }

    /// The tabs `MainTabs` draws for this person. Selecting any other one leaves nothing on screen.
    private func hasTab(_ t: AppTab) -> Bool {
        switch HomeStore.shared.role {
        case .admin, .adult, .tablet: [.home, .house, .media, .family, .apps].contains(t)
        case .child: [.home, .myRoom, .watch, .chores].contains(t)
        case .guest: [.home, .space].contains(t)
        case .pending: true     // also before the hub said who this is: a link that starts the app waits in its tab
        }
    }

    /// A link to a tab this person doesn't have (a child's digest lives under Apps, which children don't have): the
    /// same screens open on Home when they may see them, else just Home.
    private func land(_ ds: [Destination]) {
        tab = .home
        paths[.home] = ds.allSatisfy { allows($0) } ? ds : []
    }

    /// Open several screens at once (Weather › an alert), as `show` does for one.
    private func stack(_ t: AppTab, _ ds: [Destination]) {
        if inPlace { paths[tab, default: []] += ds; return }
        guard hasTab(t) else { land(ds); return }
        tab = t
        paths[t] = ds
    }

    private var inPlace = false

    /// Screens under Systems: on the Apps tab under Systems.
    private func openSystems(_ ds: [Destination]) {
        stack(.apps, [.systems] + ds)
    }

    /// Follow a reference the person tapped (a temperature, a device, a person…): open it on top of
    /// this screen. Skips it when that exact screen is already on top.
    func follow(_ d: Destination) {
        guard paths[tab]?.last != d else { return }
        go(d)
    }

    /// Follow a thomascreek:// reference from the hub (a card, a status line, an answer) in place.
    /// Anything the link rules don't allow for this person falls back exactly as a deep link does.
    func follow(_ url: URL) {
        guard url.scheme == "thomascreek" || url.scheme == "christmaslights" else {
            UIApplication.shared.open(url); return
        }
        inPlace = true
        defer { inPlace = false }
        open(url)
    }

    /// Whether this person may open a screen from a link. Mirrors the hub's capabilities; the hub refuses anyway.
    func allows(_ d: Destination) -> Bool {
        let store = HomeStore.shared
        let me = store.me
        let kid = store.role == .child
        switch d {
        case .weather, .weatherPlace, .weatherAlert, .weatherRadar, .weatherOutlook, .today: return true
        case .climate: return !kid && store.role != .guest
        case .climateHistory: return me?.can(.climateAll) == true || me?.can(.climateOwnRoom) == true
        case .device(let id):
            guard let dev = store.home?.device(id) else { return false }
            return !kid && store.role != .guest && Self.deviceAllowed(dev, me)
        case .room, .roomGroup, .dollhouse: return !kid && store.role != .guest
        case .person: return store.role.isGrownUp
        case .camera, .cameraEvent, .cameras: return me?.can(.cameras) == true
        case .doors: return me?.can(.doors) == true
        case .kitchen, .appliances: return me?.can(.appliances) == true
        case .workshop, .printLibrary: return me?.can(.appliances) == true || kid
        case .storage, .nasApps, .nasApp, .nasLogs, .nasUpdates, .nasSettings: return store.role == .admin
        case .systems, .activity: return me?.can(.systems) == true || me?.can(.activity) == true
        case .people, .feedback, .vpnPool, .hubWeb, .houseBrain, .brainRun, .upkeep, .deviceNames: return store.role == .admin
        case .trips, .trip, .tripDay: return me?.can(.tripsView) == true
        case .recipe, .recipes, .meals, .dinners, .recipeSections: return true
        case .tvGuide, .tvSeries, .tvMovie: return me?.can(.mediaAll) == true || me?.can(.mediaOwnTV) == true
        case .houseRemote: return store.role != .guest
        case .calendar, .shopping, .inventory, .chores: return !kid && store.role != .guest
        case .kidNet: return me?.can(.networkManage) == true
        case .netActivity: return store.role == .admin || store.role == .adult
        case .doorAlerts, .channelHealth, .tvBedtime, .ambiance: return store.role.isGrownUp
        case .alertSettings, .routines, .taste, .learnedUse, .homeSuggestions: return store.role != .guest && store.role != .pending
        default: return !kid && store.role != .guest
        }
    }

    private static func deviceAllowed(_ d: DeviceItem, _ me: Me?) -> Bool {
        switch d.kind {
        case .lock, .garage: me?.can(.doors) == true
        case .camera: me?.can(.cameras) == true
        case .oven, .vacuum, .printer, .shower: me?.can(.appliances) == true
        case .climate: me?.can(.climateAll) == true || me?.can(.climateOwnRoom) == true
        default: true
        }
    }

    func popToRoot() { paths[tab] = [] }

    /// Back to Home with nothing open (starting or ending "View as": the tabs change underneath).
    func reset() {
        paths = [:]; tab = .home
        showInbox = false; showProfile = false; showVPN = false; showOffline = false; showSearch = false; showAssistant = false
        showEditHome = false; showViewAs = false; youtubeAdd = nil; tvApprove = nil; hubWebCode = nil
    }

    /// A link from outside (a push, a widget, Siri, another app). It opens behind a sheet that is still up, where
    /// nobody sees it, so the sheet goes first. A scanned code opens over whatever is there.
    func openFromOutside(_ url: URL) {
        let scanned = url.isFileURL || url.host == "tv" || (url.query ?? "").contains("code=")
        let asking = ["ask", "talk"].contains(url.host ?? "")
        let covered = showInbox || showProfile || showVPN || showOffline || showSearch || showEditHome || showViewAs
            || (showAssistant && !asking)
        guard covered, !scanned else { open(url); return }
        showInbox = false; showProfile = false; showVPN = false; showOffline = false; showSearch = false
        showEditHome = false; showViewAs = false
        if !asking { showAssistant = false }
        Task { @MainActor in
            try? await Task.sleep(for: .milliseconds(450))
            open(url)
        }
    }

    /// thomascreek://room/kitchen, thomascreek://inbox, christmaslights://show ...
    func open(_ url: URL) {
        if url.isFileURL { if url.pathExtension.lowercased() == "conf" { vpnImport = url }; return }
        let parts = [url.host ?? ""] + url.pathComponents.filter { $0 != "/" }
        let role = HomeStore.shared.role
        let kid = role == .child
        switch parts.first ?? "" {
        case "home", "": show(.home)
        case "ask", "talk":
            showAssistant = true
            if parts.first == "talk" { Task { await AssistantModel.shared.startListening(screen: screenName) } }
        case "show", "lights", "holiday": kid ? show(.home, .holiday) : show(.house, .holiday)
        case "tree", "christmas-tree": kid ? show(.home, .tree) : show(.house, .tree)
        case "house-guide": if !kid { show(.house, .houseGuide(parts.count > 1 ? parts[1] : "")) }
        case "house3d": show(.house, .house3D)
        case "controllers": show(.house, .holidayControllers)
        case "alerts", "inbox": showInbox = true
        case "apps", "all": showAllApps()
        case "watch": kid ? show(.watch) : show(.media, .watch)
        case "appliances": if !kid { show(.house, .appliances) }
        case "outdoor", "irrigation": if !kid { show(.house, .outdoor) }
        case "hidden-devices": if role == .admin { show(.house, .hiddenDevices) }
        case "ambiance": if role.isGrownUp { show(.media, .ambiance) }
        case "door-tv": if role.isGrownUp { show(.media, .doorAlerts) }
        case "channel-health": if role.isGrownUp { show(.media, .channelHealth) }
        case "tv-bedtime": if role.isGrownUp { show(.family, .tvBedtime) }
        case "alert-settings": if role != .guest && role != .pending { show(.apps, .alertSettings) }
        case "routines", "digest": if role != .guest && role != .pending { show(.apps, .routines) }
        case "taste": if role != .guest && role != .pending { show(.apps, .taste) }
        case "use": if role != .guest && role != .pending { show(.apps, .learnedUse) }
        case "suggestions": if role != .guest && role != .pending { show(.apps, .homeSuggestions) }
        case "room": if parts.count > 1 { kid ? show(.myRoom) : show(.house, .room(parts[1])) }
        case "rooms": if parts.count > 1 { kid ? show(.myRoom) : show(.house, .roomGroup(parts[1])) }
        case "dollhouse", "living-room", "livingroom":
            let id = parts.count > 1 ? parts[1] : "living_room"
            kid ? show(.myRoom) : show(.house, .dollhouse(id))
        case "camera": if parts.count > 1 { show(.house, .camera(parts[1])) } else { show(.house, .cameras) }
        case "doors", "garage": show(.house, .doors)
        case "kitchen", "oven": kid ? show(.home) : show(.family, .kitchen(parts.count > 1 ? parts[1] : nil))
        case "dinners", "meals": kid ? show(.home) : show(.family, .meals)
        case "recipes": kid ? show(.home) : show(.family, .recipes)
        case "sections": kid ? show(.home) : show(.family, .recipeSections)
        case "holidays", "feasts": if !kid { show(.family, parts.count > 1 ? .feast(parts[1]) : .feasts) }
        case "shoplist": if !kid { show(.family, .shopBuilder([])) }
        case "recipe": if parts.count > 1 { show(kid ? .home : .family, .recipe(parts[1])) }
        case "kids": if !kid { show(.family, .kidNet) }
        case "workshop", "printer", "printers":
            let lib = parts.count > 1 && parts[1] == "library"
            kid ? show(.home, lib ? .printLibrary : .workshop) : show(.house, lib ? .printLibrary : .workshop)
        case "event": if parts.count > 1, !kid { show(.house, .cameraEvent(parts[1])) }
        case "chores": kid ? show(.chores) : show(.family, .chores)
        case "trips", "trip":
            let id = parts.count > 1 ? Int(parts[1]) : nil
            let tab: AppTab = kid ? .home : .family
            show(tab, id.map { Destination.trip($0) } ?? (kid ? nil : Destination.trips))
        case "requests": kid ? show(.watch) : show(.media, .requests)
        case "guide", "tv-guide": show(kid ? .watch : .media, .tvGuide)
        case "media":
            // thomascreek://media/requests/123 (the "ready to watch" push), thomascreek://media/ask
            let t: AppTab = kid ? .watch : .media
            if parts.count > 2, parts[1] == "requests" { stack(t, (kid ? [] : [.requests]) + [.mediaRequest(parts[2])]) }
            else if parts.count > 1, parts[1] == "requests" { kid ? show(.watch) : show(.media, .requests) }
            else if parts.count > 1, parts[1] == "ask" { show(t, .askMedia) }
            else { show(t) }
        case "youtube":
            // thomascreek://youtube/add?url=<link> (shared in), or the note parents get when a child adds one.
            let link = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "url" }?.value
            if parts.count > 1 && parts[1] == "add" || link != nil {
                show(kid ? .watch : .media); youtubeAdd = link ?? ""
            } else if role == .admin || role == .adult { show(.family, .youtube) } else { show(.watch) }
        case "systems", "storage": show(.systems, parts.first == "storage" ? .storage : nil)
        case "upkeep": if role == .admin { show(.systems, .upkeep) } else { show(.home) }
        case "nas":
            guard role == .admin else { show(.home); break }
            switch parts.count > 1 ? parts[1] : "" {
            case "app" where parts.count > 2: openSystems([.storage, .nasApp(parts[2])])
            case "updates": openSystems([.storage, .nasUpdates])
            case "apps": openSystems([.storage, .nasApps(nil)])
            default: show(.systems, .storage)
            }
        case "people", "devices": show(role == .admin ? .systems : .home, role == .admin ? .people : nil); if role != .admin { showProfile = true }
        case "activity": show(.systems, .activity)
        case "settings", "profile": showProfile = true
        case "vpn": if !kid { showVPN = true }
        case "favorites", "edit-home": if !kid { show(.home) }; showEditHome = true
        case "view-as": if role == .admin { showProfile = true }
        case "search": startSearch(URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "q" }?.value)
        case "tvs":
            // thomascreek://tvs, /tvs/fleet (install and update on every TV, admins), /tvs/<install_id> (one TV's detail),
            // /tvs/<install_id>/move (Move to, from the Now playing Live Activity; anyone the hub let see that TV)
            if parts.count > 2, parts[2] == "move" {
                moveFrom = MoveRequest(id: parts[1])
            } else if role == .admin, parts.count > 1, parts[1] == "fleet" {
                stack(.media, [.tvSetup, .tvFleet])
            } else if role == .admin || role == .adult {
                if parts.count > 1 { stack(.media, [.tvSetup, .tvDetail(parts[1])]) } else { show(.media, .tvSetup) }
            } else { show(.home) }
        case "play":
            // thomascreek://play?kind=episode&episode_id=…&series_id=…&title=… (the hub's "New for you" card).
            let q = Dictionary((URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []).map { ($0.name, $0.value ?? "") },
                               uniquingKeysWith: { a, _ in a })
            let title = q["title"].flatMap { $0.isEmpty ? nil : $0 } ?? "Play"
            if let episode = q["episode_id"], !episode.isEmpty {
                playRequest = TVPlayRequest(title: title, kind: "episode", seriesId: q["series_id"], episodeId: episode)
            } else if let movie = q["movie_id"], !movie.isEmpty {
                playRequest = TVPlayRequest(title: title, kind: "movie", movieId: movie)
            } else if let series = q["series_id"], !series.isEmpty {
                show(kid ? .watch : .media, .tvSeries(series))
            }
        case "tv":
            // thomascreek://tv/fleet (from tvfleet alerts), or thomascreek://tv/{code} (approval QR).
            if parts.count > 1, parts[1] == "fleet" {
                if role == .admin { stack(.media, [.tvSetup, .tvFleet]) }
            } else {
                let code = parts.count > 1 ? parts[1] : ""
                if !code.isEmpty { tvApprove = code }
            }
        case "remote": if parts.count > 1, !kid { show(.media, .remote(parts[1])) } else if kid { show(.myRoom) }
        case "climate":
            // thomascreek://climate, /climate/<entity_id> (one thermostat's history)
            if parts.count > 1, parts[1].hasPrefix("climate.") {
                if kid { show(.myRoom, .climateHistory(parts[1])) } else { stack(.house, [.climate, .climateHistory(parts[1])]) }
            } else { kid ? show(.myRoom) : show(.house, .climate) }
        case "music": if !kid { show(.media, .music) }
        case "sport", "teams": kid ? show(.watch, .myTeams) : show(.media, .myTeams)   // sport/game/<id> from a game alert
        case "calendar": if !kid { show(.family, .calendar) }
        case "shopping": if !kid { show(.family, .shopping) }
        case "inventory": if !kid { show(.family, .inventory) }
        case "pipeline": if !kid { show(.media, .pipeline) }
        case "kidsipads", "sends": kid ? show(.watch) : show(.media, .kidsIPads)
        case "hubweb":
            // thomascreek://hubweb, /hubweb?next=/admin/connections%23keys (a "Needs you" line opens the page it names)
            // /hubweb?code=ABCDEFGH: a browser asks to be signed in. The sheet shows which one; nothing happens unseen.
            let items = URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems ?? []
            if let code = items.first(where: { $0.name == "code" })?.value, !code.isEmpty { hubWebCode = code; break }
            let next = items.first { $0.name == "next" }?.value
            hubWebNext = (role == .admin && next?.hasPrefix("/admin") == true) ? next : nil
            show(.systems, .hubWeb)
        case "vpnpool": show(.systems, .vpnPool)
        case "network": if role == .admin { show(.systems, .netActivity) } else if role == .adult { show(.family, .netActivity) }
        case "devicenames": show(.systems, .deviceNames)
        case "brain": show(.systems, .houseBrain)
        case "downloads": showOffline = true
        case "today": show(.home, .today)
        case "weather":
            // thomascreek://weather, /weather/alert/<id> (pushes and the warning card), /weather/radar, /weather/outlook
            let sub = parts.count > 1 ? parts[1] : ""
            if kid { show(.home, .weather) }
            else if sub == "alert", parts.count > 2 { stack(.home, [.weather, .weatherAlert(parts[2...].joined(separator: "/"))]) }
            else if sub == "radar" { stack(.home, [.weather, .weatherRadar]) }
            else if sub == "outlook" { stack(.home, [.weather, .weatherOutlook]) }
            else if sub == "place", parts.count > 2 { show(.home, .weatherPlace(parts[2...].joined(separator: "/"))) }
            else { show(.home, .weather) }
        case "device":
            // thomascreek://device/<entity id>: the device's own page (kids get their room).
            if parts.count > 1 {
                let d = Destination.device(parts[1...].joined(separator: "/"))
                if allows(d) { show(.house, d) } else if kid { show(.myRoom) }
            }
        case "person":
            if parts.count > 1, role.isGrownUp { show(.family, .person(parts[1])) }
        case "leaving", "lastout": if !kid { show(.home, .leaving) }
        case "intercom", "announce", "dinner": if !kid { show(.family, .intercom) }
        case "guests", "guestpass": if !kid { show(.family, .guestPasses) }
        case "bedtime", "bedtimes": if !kid { show(.family, .bedtimes) }
        case "ratings", "kid-ratings": if !kid { show(.family, .kidRatings) }
        case "feedback": if role == .admin { show(.systems, .feedback) }
        case "tell": TellDylan.shared.open()
        default: show(.home)
        }
    }

    func openCategory(_ cat: String?) {
        switch cat ?? "" {
        case "health", "manager": show(.house, .holidayControllers)
        case "renders", "scene", "show", "control", "weather", "summary": open(URL(string: "thomascreek://holiday")!)
        case "approval", "request": showInbox = true
        default: showInbox = true
        }
    }
}

struct MoveRequest: Identifiable, Hashable { var id: String }

extension Destination {
    /// `room("abc")` -> `room:abc`, `climate` -> `climate`, `trip(4)` -> `trip:4`: the case name and its first id.
    var askKey: String {
        guard let c = Mirror(reflecting: self).children.first, let kind = c.label else { return String(describing: self) }
        return kind + (Self.firstID(c.value).map { ":" + String($0.prefix(160)) } ?? "")
    }

    private static func firstID(_ v: Any) -> String? {
        let m = Mirror(reflecting: v)
        if m.displayStyle == .optional || m.displayStyle == .tuple { return m.children.first.flatMap { firstID($0.value) } }
        if let s = v as? String { return s }
        if let i = v as? Int { return String(i) }
        if let a = v as? [String] { return a.first }
        return nil
    }
}
