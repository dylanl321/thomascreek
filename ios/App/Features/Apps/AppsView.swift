import SwiftUI
import Observation

/// Static mapping between SwiftUI `Destination` cases and hub app ids (`server/hub/apps.py`),
/// plus a role-filtered offline fallback before `GET /v1/apps` responds.
enum AppCatalog {
    struct Meta: Hashable {
        let id: String
        let title: String
        let detail: String
        let symbol: String
        let url: String
        let group: String
    }

    static func forDestination(_ d: Destination) -> Meta? {
        switch d {
        case .doors: Meta(id: "doors", title: "Doors and garage", detail: "Garage doors and locks", symbol: "door.garage.closed", url: "thomascreek://doors", group: "house")
        case .cameras: Meta(id: "cameras", title: "Cameras", detail: "All cameras and recent events", symbol: "video.fill", url: "thomascreek://camera", group: "house")
        case .climate: Meta(id: "climate", title: "Climate", detail: "Thermostats and steam shower", symbol: "thermometer.medium", url: "thomascreek://climate", group: "house")
        case .house3D: Meta(id: "house3d", title: "House in 3D", detail: "Interactive rooms and map", symbol: "cube.transparent", url: "thomascreek://house3d", group: "house")
        case .appliances: Meta(id: "appliances", title: "Appliances", detail: "Washer, dryer, vacuums and steam", symbol: "washer.fill", url: "thomascreek://appliances", group: "house")
        case .outdoor: Meta(id: "outdoor", title: "Outdoor", detail: "Sprinklers and irrigation", symbol: "drop.fill", url: "thomascreek://outdoor", group: "house")
        case .workshop: Meta(id: "workshop", title: "Workshop", detail: "3D printers", symbol: "printer.fill", url: "thomascreek://workshop", group: "house")
        case .printLibrary: Meta(id: "print-library", title: "Print library", detail: "Saved 3D models to print", symbol: "cube.box.fill", url: "thomascreek://workshop/library", group: "house")
        case .holiday: Meta(id: "holiday", title: "Holiday lights", detail: "Show, looks and schedule", symbol: "sparkles", url: "thomascreek://holiday", group: "house")
        case .holidayControllers: Meta(id: "controllers", title: "Show controllers", detail: "Light controllers and health", symbol: "bolt.horizontal.circle.fill", url: "thomascreek://controllers", group: "house")
        case .tree: Meta(id: "tree", title: "Christmas tree", detail: "The tree's lights", symbol: "tree.fill", url: "thomascreek://tree", group: "house")
        case .weather: Meta(id: "weather", title: "Weather", detail: "Now, hourly, 10 days and radar", symbol: "cloud.sun.fill", url: "thomascreek://weather", group: "house")
        case .leaving: Meta(id: "leaving", title: "Leaving", detail: "Lock up and turn things off", symbol: "key.horizontal.fill", url: "thomascreek://leaving", group: "house")
        case .houseGuide: Meta(id: "house-guide", title: "House guide", detail: "How the house works, offline", symbol: "book.pages.fill", url: "thomascreek://house-guide", group: "house")
        case .tvGuide: Meta(id: "guide", title: "TV guide", detail: "Live TV, shows and movies on a TV", symbol: "play.tv.fill", url: "thomascreek://guide", group: "watch")
        case .watch: Meta(id: "watch", title: "Movies and shows", detail: "Browse the library to play on a TV", symbol: "film.stack.fill", url: "thomascreek://watch", group: "watch")
        case .myTeams: Meta(id: "teams", title: "My teams", detail: "Follow teams and their games", symbol: "sportscourt.fill", url: "thomascreek://teams", group: "watch")
        case .music: Meta(id: "music", title: "Music", detail: "Speakers around the house", symbol: "hifispeaker.2.fill", url: "thomascreek://music", group: "watch")
        case .intercom: Meta(id: "intercom", title: "Intercom", detail: "Announce on the speakers, call dinner", symbol: "megaphone.fill", url: "thomascreek://intercom", group: "watch")
        case .requests: Meta(id: "requests", title: "Requests", detail: "Films and shows asked for", symbol: "tray.and.arrow.down.fill", url: "thomascreek://requests", group: "watch")
        case .ambiance: Meta(id: "ambiance", title: "Ambiance", detail: "Ambient scenes and schedules on TVs", symbol: "sparkles.tv", url: "thomascreek://ambiance", group: "watch")
        case .doorAlerts: Meta(id: "door-tv", title: "Door on the TV", detail: "Doorbell alerts on the TVs", symbol: "bell.and.waves.left.and.right", url: "thomascreek://door-tv", group: "watch")
        case .channelHealth: Meta(id: "channel-health", title: "Channel health", detail: "Live TV channel status", symbol: "antenna.radiowaves.left.and.right", url: "thomascreek://channel-health", group: "watch")
        case .recipes: Meta(id: "recipes", title: "Recipes", detail: "Every recipe in Mealie", symbol: "book.fill", url: "thomascreek://recipes", group: "kitchen")
        case .meals, .dinners: Meta(id: "dinners", title: "Dinners", detail: "This week's meal plan", symbol: "fork.knife", url: "thomascreek://dinners", group: "kitchen")
        case .shopping: Meta(id: "shopping", title: "Shopping list", detail: "Add and tick off", symbol: "cart.fill", url: "thomascreek://shopping", group: "kitchen")
        case .shopBuilder: Meta(id: "shop-meals", title: "Shop for meals", detail: "Build a grocery list from meals", symbol: "list.bullet.clipboard", url: "thomascreek://shoplist", group: "kitchen")
        case .kitchen: Meta(id: "kitchen", title: "Kitchen", detail: "Ovens and timers", symbol: "oven.fill", url: "thomascreek://kitchen", group: "kitchen")
        case .feasts: Meta(id: "feasts", title: "Holiday feasts", detail: "Menus, prep and cooking timelines", symbol: "leaf.fill", url: "thomascreek://feasts", group: "kitchen")
        case .kidNet: Meta(id: "kids-devices", title: "Kids' devices", detail: "Pause, more time, schedules", symbol: "wifi", url: "thomascreek://kids", group: "family")
        case .netActivity: Meta(id: "kids-online", title: "Kids online", detail: "What their devices used, in plain words", symbol: "network", url: "thomascreek://network", group: "family")
        case .kidsIPads: Meta(id: "kids-ipads", title: "Kids' iPads", detail: "Send shows, see what's on them", symbol: "ipad.and.arrow.forward", url: "thomascreek://kidsipads", group: "family")
        case .youtube: Meta(id: "youtube", title: "YouTube for the kids", detail: "Channels and videos saved for them", symbol: "play.rectangle.fill", url: "thomascreek://youtube", group: "family")
        case .bedtimes: Meta(id: "bedtimes", title: "Bedtimes", detail: "Kids' night screen and bedtimes", symbol: "moon.stars.fill", url: "thomascreek://bedtimes", group: "family")
        case .tvBedtime: Meta(id: "tv-bedtime", title: "Kids' TV", detail: "Daily TV time limits and lock", symbol: "tv.and.mediabox", url: "thomascreek://tv-bedtime", group: "family")
        case .kidRatings: Meta(id: "ratings", title: "Kids' ratings", detail: "What each child may watch", symbol: "checkmark.shield.fill", url: "thomascreek://ratings", group: "family")
        case .chores: Meta(id: "chores", title: "Chores", detail: "Jobs, stars and rewards", symbol: "star.fill", url: "thomascreek://chores", group: "family")
        case .calendar: Meta(id: "calendar", title: "Calendar", detail: "The family calendar", symbol: "calendar", url: "thomascreek://calendar", group: "family")
        case .today: Meta(id: "today", title: "Today", detail: "The day's plan for the family", symbol: "sun.max.fill", url: "thomascreek://today", group: "family")
        case .trips: Meta(id: "trips", title: "Trips", detail: "Plans, places and packing", symbol: "suitcase.rolling.fill", url: "thomascreek://trips", group: "family")
        case .inventory: Meta(id: "inventory", title: "Where things are", detail: "Search the house inventory", symbol: "shippingbox.fill", url: "thomascreek://inventory", group: "family")
        case .guestPasses: Meta(id: "guests", title: "Guest passes", detail: "Let someone in for a while", symbol: "ticket.fill", url: "thomascreek://guests", group: "family")
        case .alertSettings: Meta(id: "alert-settings", title: "Alert settings", detail: "Choose what pings you", symbol: "bell.badge", url: "thomascreek://alert-settings", group: "systems")
        case .routines: Meta(id: "routines", title: "Digest and routines", detail: "Daily digest and learned routines", symbol: "wand.and.stars", url: "thomascreek://routines", group: "systems")
        case .taste: Meta(id: "taste", title: "What you like to watch", detail: "Genres and picks for you", symbol: "heart.text.square", url: "thomascreek://taste", group: "systems")
        case .learnedUse: Meta(id: "use", title: "What the house learned", detail: "Most-used things and quiet offers", symbol: "hand.tap", url: "thomascreek://use", group: "systems")
        case .homeSuggestions: Meta(id: "suggestions", title: "Suggestions on Home", detail: "Choose which smart cards appear", symbol: "sparkles.rectangle.stack", url: "thomascreek://suggestions", group: "systems")
        case .tvSetup: Meta(id: "tv-setup", title: "TVs and remotes", detail: "Add and manage TVs and boxes", symbol: "tv.badge.wifi", url: "thomascreek://tvs", group: "systems")
        case .tvFleet: Meta(id: "tv-fleet", title: "Thomas Creek TV fleet", detail: "Install and update on all Android TVs", symbol: "square.and.arrow.down.on.square", url: "thomascreek://tvs/fleet", group: "systems")
        case .pipeline: Meta(id: "pipeline", title: "Downloads in progress", detail: "Sonarr and Radarr queue", symbol: "arrow.down.doc.fill", url: "thomascreek://pipeline", group: "systems")
        case .systems: Meta(id: "systems", title: "Systems", detail: "NAS, apps and services", symbol: "server.rack", url: "thomascreek://systems", group: "systems")
        case .storage: Meta(id: "storage", title: "NAS and apps", detail: "Pools, drives, alerts and apps", symbol: "externaldrive.fill.badge.checkmark", url: "thomascreek://nas", group: "systems")
        case .nasApps: Meta(id: "nas-apps", title: "NAS apps", detail: "Start, stop, restart, logs", symbol: "shippingbox.and.arrow.backward.fill", url: "thomascreek://nas/apps", group: "systems")
        case .nasUpdates: Meta(id: "nas-updates", title: "App updates", detail: "Update NAS apps", symbol: "arrow.triangle.2.circlepath.circle.fill", url: "thomascreek://nas/updates", group: "systems")
        case .people: Meta(id: "people", title: "People and phones", detail: "Roles, rooms and devices", symbol: "person.2.badge.key.fill", url: "thomascreek://people", group: "systems")
        case .vpnPool: Meta(id: "vpn-pool", title: "VPN configs", detail: "WireGuard configs for phones", symbol: "key.fill", url: "thomascreek://vpnpool", group: "systems")
        case .activity: Meta(id: "activity", title: "Activity", detail: "Who did what", symbol: "clock.arrow.circlepath", url: "thomascreek://activity", group: "systems")
        case .hiddenDevices: Meta(id: "hidden-devices", title: "Hidden devices", detail: "Clean up devices and set up rooms", symbol: "eye.slash", url: "thomascreek://hidden-devices", group: "systems")
        case .deviceNames: Meta(id: "devicenames", title: "Device names", detail: "Approve plain names for devices", symbol: "character.cursor.ibeam", url: "thomascreek://devicenames", group: "systems")
        case .upkeep: Meta(id: "upkeep", title: "House upkeep", detail: "Chores for the house that can wait", symbol: "wrench.and.screwdriver.fill", url: "thomascreek://upkeep", group: "systems")
        case .houseBrain: Meta(id: "brain", title: "House brain", detail: "Background AI: cards, spend, run log", symbol: "sparkles", url: "thomascreek://brain", group: "systems")
        case .hubWeb: Meta(id: "hub-web", title: "Hub web page", detail: "Sign in on a computer to add keys", symbol: "globe", url: "thomascreek://hubweb", group: "systems")
        default: nil
        }
    }

    private static let groupTitles: [(String, String)] = [
        ("house", "House & Places"),
        ("watch", "Watch & Music"),
        ("kitchen", "Kitchen & Food"),
        ("family", "Kids & Family"),
        ("systems", "You & Systems"),
    ]

    private static let staticFallback: [Meta] = [
        Meta(id: "doors", title: "Doors and garage", detail: "Garage doors and locks", symbol: "door.garage.closed", url: "thomascreek://doors", group: "house"),
        Meta(id: "cameras", title: "Cameras", detail: "All cameras and recent events", symbol: "video.fill", url: "thomascreek://camera", group: "house"),
        Meta(id: "climate", title: "Climate", detail: "Thermostats and steam shower", symbol: "thermometer.medium", url: "thomascreek://climate", group: "house"),
        Meta(id: "weather", title: "Weather", detail: "Now, hourly, 10 days and radar", symbol: "cloud.sun.fill", url: "thomascreek://weather", group: "house"),
        Meta(id: "guide", title: "TV guide", detail: "Live TV, shows and movies on a TV", symbol: "play.tv.fill", url: "thomascreek://guide", group: "watch"),
        Meta(id: "music", title: "Music", detail: "Speakers around the house", symbol: "hifispeaker.2.fill", url: "thomascreek://music", group: "watch"),
        Meta(id: "recipes", title: "Recipes", detail: "Every recipe in Mealie", symbol: "book.fill", url: "thomascreek://recipes", group: "kitchen"),
        Meta(id: "dinners", title: "Dinners", detail: "This week's meal plan", symbol: "fork.knife", url: "thomascreek://dinners", group: "kitchen"),
        Meta(id: "shopping", title: "Shopping list", detail: "Add and tick off", symbol: "cart.fill", url: "thomascreek://shopping", group: "kitchen"),
        Meta(id: "kids-devices", title: "Kids' devices", detail: "Pause, more time, schedules", symbol: "wifi", url: "thomascreek://kids", group: "family"),
        Meta(id: "chores", title: "Chores", detail: "Jobs, stars and rewards", symbol: "star.fill", url: "thomascreek://chores", group: "family"),
        Meta(id: "calendar", title: "Calendar", detail: "The family calendar", symbol: "calendar", url: "thomascreek://calendar", group: "family"),
        Meta(id: "trips", title: "Trips", detail: "Plans, places and packing", symbol: "suitcase.rolling.fill", url: "thomascreek://trips", group: "family"),
        Meta(id: "inbox", title: "Inbox and alert history", detail: "Everything from the last 30 days", symbol: "bell.badge.fill", url: "thomascreek://inbox", group: "systems"),
        Meta(id: "profile", title: "Profile", detail: "Your name, this device, appearance", symbol: "person.crop.circle", url: "thomascreek://profile", group: "systems"),
        Meta(id: "systems", title: "Systems", detail: "NAS, apps and services", symbol: "server.rack", url: "thomascreek://systems", group: "systems"),
    ]

    @MainActor
    static func fallback(store: HomeStore) -> AppsDirectory {
        let me = store.me
        let role = store.role
        let pinnedIDs = Set(SettingsStore.shared.favorites(.app).map(\.id))
        let allowed = staticFallback.filter { m in
            switch m.id {
            case "doors": me?.can(.doors) == true
            case "cameras": me?.can(.cameras) == true
            case "climate": me?.can(.climateAll) == true
            case "guide": role.isGrownUp
            case "music": me?.can(.mediaAll) == true
            case "recipes", "dinners", "calendar": me?.can(.familyView) == true && role.isGrownUp
            case "shopping": me?.can(.shoppingAdd) == true && role.isGrownUp
            case "kids-devices": me?.can(.networkManage) == true
            case "chores": role == .admin || role == .adult || role == .child
            case "trips": me?.can(.tripsView) == true
            case "systems": me?.can(.systems) == true
            default: role != .pending
            }
        }
        let entries = allowed.map {
            AppEntry(id: $0.id, title: $0.title, detail: $0.detail, symbol: $0.symbol,
                     url: $0.url, group: $0.group, tone: "off", pinned: pinnedIDs.contains($0.id))
        }
        let groups = groupTitles.compactMap { gid, gtitle -> AppGroup? in
            let items = entries.filter { $0.group == gid }
            return items.isEmpty ? nil : AppGroup(id: gid, title: gtitle, items: items)
        }
        let pinned = SettingsStore.shared.favorites(.app).compactMap { fav in entries.first { $0.id == fav.id } }
        return AppsDirectory(pinned: pinned, frequent: [], groups: groups)
    }
}

/// Loads `GET /v1/apps` from the hub and merges live per-person pins from `SettingsStore`.
@MainActor
@Observable
final class AppsStore {
    static let shared = AppsStore()

    private(set) var directory: AppsDirectory?
    private var directoryOwner: String?
    private(set) var loading = false

    func ownerKey(store: HomeStore) -> String {
        "\(store.me?.person.id ?? ""):\(store.role.rawValue):\(store.previewing?.id ?? ""):\(HubClient.viewAs ?? "")"
    }

    func load(force: Bool = false) async {
        let store = HomeStore.shared
        guard store.role != .pending else { return }
        let key = ownerKey(store: store)
        if !force, directory != nil, directoryOwner == key { return }
        if loading, directoryOwner == key, !force { return }
        loading = true
        defer { loading = false }
        if let fresh: AppsDirectory = await hubQuiet("apps", { try await HubClient.shared.get("/v1/apps", as: AppsDirectory.self) }),
           key == ownerKey(store: HomeStore.shared) {
            directory = fresh
            directoryOwner = key
        }
    }

    func loadIfNeeded() async {
        let key = ownerKey(store: HomeStore.shared)
        if directory == nil || directoryOwner != key { await load() }
    }

    func current(store: HomeStore) -> AppsDirectory {
        let validDirectory = (directoryOwner == ownerKey(store: store)) ? directory : nil
        let base = validDirectory ?? AppCatalog.fallback(store: store)
        let pinnedIDs = SettingsStore.shared.favorites(.app).map(\.id)
        let pinnedSet = Set(pinnedIDs)
        var byID: [String: AppEntry] = [:]
        let groups = base.groups.map { g in
            let updated = g.items.map { item -> AppEntry in
                var copy = item
                copy.pinned = pinnedSet.contains(item.id)
                byID[copy.id] = copy
                return copy
            }
            return AppGroup(id: g.id, title: g.title, items: updated)
        }
        let pinned = pinnedIDs.compactMap { byID[$0] }
        let frequent = base.frequent.compactMap { item -> AppEntry? in
            guard let live = byID[item.id], !pinnedSet.contains(item.id) else { return nil }
            return live
        }
        return AppsDirectory(pinned: pinned, frequent: frequent, groups: groups)
    }

    func allEntries(store: HomeStore) -> [AppEntry] {
        current(store: store).groups.flatMap(\.items)
    }

    func title(for id: String) -> String? {
        current(store: HomeStore.shared).groups.flatMap(\.items).first { $0.id == id }?.title
    }

    func symbol(for id: String) -> String? {
        current(store: HomeStore.shared).groups.flatMap(\.items).first { $0.id == id }?.symbol
    }

    /// Dock items: pinned apps first, else the hub's frequent picks, else a short starter set.
    func dockEntries(store: HomeStore, limit: Int = 6) -> (items: [AppEntry], usingPinned: Bool) {
        let dir = current(store: store)
        if !dir.pinned.isEmpty { return (Array(dir.pinned.prefix(limit)), true) }
        if !dir.frequent.isEmpty { return (Array(dir.frequent.prefix(limit)), false) }
        let starterIDs = ["recipes", "kids-devices", "shopping", "cameras", "doors", "trips"]
        let all = dir.groups.flatMap(\.items)
        var picked = starterIDs.compactMap { id in all.first { $0.id == id } }
        if picked.count < limit {
            let have = Set(picked.map(\.id))
            picked += all.filter { !have.contains($0.id) }.prefix(limit - picked.count)
        }
        return (Array(picked.prefix(limit)), false)
    }

    func searchableItems(store: HomeStore) -> [AppEntry] {
        allEntries(store: store)
    }

    func open(_ item: AppEntry, router: Router) {
        AppMetrics.shared.use("app:\(item.id)", label: item.title)
        if let url = URL(string: item.url) {
            router.follow(url)
        }
    }
}

/// Flat launcher tab showing every app, system and feature screen with live status subtitles.
struct AppsView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    @State private var query = ""
    @State private var filter = "all"

    private let grid = [GridItem(.adaptive(minimum: 155), spacing: 10)]

    var body: some View {
        let dir = AppsStore.shared.current(store: store)
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if q.isEmpty {
                    filterBar(dir.groups)
                    if filter == "all" {
                        if !dir.pinned.isEmpty {
                            SectionHeader(title: "Pinned") {
                                MoreButton("Edit") { router.showEditHome = true }
                            }
                            appGrid(dir.pinned)
                        }
                        if !dir.frequent.isEmpty {
                            SectionHeader("Used most")
                            appGrid(dir.frequent)
                        }
                    }
                    let shown = dir.groups.filter { filter == "all" || $0.id == filter }
                    ForEach(shown) { group in
                        SectionHeader(group.title)
                        appGrid(group.items)
                    }
                } else {
                    let hits = matches(q, in: dir.groups)
                    if !hits.isEmpty {
                        SectionHeader("\(hits.count) matching")
                        appGrid(hits)
                    } else {
                        EmptyCard(symbol: "magnifyingglass", title: "No app named \u{201C}\(q)\u{201D}",
                                  detail: "Try searching rooms, lights, recipes, films, and alerts.")
                    }
                    Button { router.startSearch(q) } label: {
                        Label("Search the whole house for \u{201C}\(q)\u{201D}", systemImage: "magnifyingglass")
                            .font(.subheadline.weight(.semibold))
                            .frame(maxWidth: .infinity).padding(.vertical, 12)
                            .background(Theme.card, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(Theme.accent)
                }
            }
            .padding(.top, 6)
            .screen()
        }
        .background(Backdrop())
        .navigationTitle("Apps")
        .topBar()
        .searchable(text: $query, prompt: "Find any app or setting")
        .task(id: AppsStore.shared.ownerKey(store: store)) { await AppsStore.shared.load(force: true) }
        .refreshable {
            await store.loadHome()
            await AppsStore.shared.load(force: true)
        }
    }

    private func filterBar(_ groups: [AppGroup]) -> some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ChipButton(title: "All", active: filter == "all") { withAnimation(.snappy) { filter = "all" } }
                ForEach(groups) { g in
                    ChipButton(title: g.title, active: filter == g.id) { withAnimation(.snappy) { filter = g.id } }
                }
            }
        }
        .scrollClipDisabled()
    }

    private func appGrid(_ items: [AppEntry]) -> some View {
        LazyVGrid(columns: grid, spacing: 10) {
            ForEach(items) { item in
                AppCardTile(item: item)
            }
        }
    }

    private func matches(_ q: String, in groups: [AppGroup]) -> [AppEntry] {
        let needle = q.lowercased()
        return groups.flatMap { g in
            g.items.filter {
                $0.title.lowercased().contains(needle)
                    || $0.detail.lowercased().contains(needle)
                    || g.title.lowercased().contains(needle)
            }
        }
    }
}

struct AppCardTile: View {
    @Environment(Router.self) private var router
    let item: AppEntry

    private var iconColor: Color {
        switch item.tone {
        case "warn": Theme.warn
        case "on": Theme.accent
        default: Theme.accent
        }
    }

    var body: some View {
        Button { AppsStore.shared.open(item, router: router) } label: {
            VStack(alignment: .leading, spacing: 8) {
                HStack(alignment: .top) {
                    IconBadge(symbol: item.symbol, color: iconColor, size: 34)
                    Spacer(minLength: 4)
                    if item.pinned {
                        Image(systemName: "star.fill")
                            .font(.caption2)
                            .foregroundStyle(Theme.star)
                            .accessibilityLabel("Pinned")
                    }
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text(item.title)
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(Theme.fg)
                        .lineLimit(1)
                    Text(item.detail)
                        .font(.caption)
                        .foregroundStyle(item.tone == "warn" ? Theme.warn : Theme.dim)
                        .lineLimit(1)
                }
            }
            .frame(maxWidth: .infinity, minHeight: 92, alignment: .topLeading)
            .card(padding: 12)
        }
        .buttonStyle(.plain)
        .contextMenu {
            FavoriteMenuItem(
                kind: .app,
                id: item.id,
                name: item.title,
                label: FavoriteRef(id: item.id, title: item.title, subtitle: nil, image: item.symbol)
            )
        }
    }
}

/// Compact pinned/frequent launcher strip for `NowView` and `HomeView`.
struct AppsDock: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    private let grid = [GridItem(.adaptive(minimum: 155), spacing: 10)]

    var body: some View {
        let dock = AppsStore.shared.dockEntries(store: store, limit: 6)
        if !dock.items.isEmpty {
            VStack(alignment: .leading, spacing: 8) {
                SectionHeader(title: "Apps") {
                    MoreButton("All apps") { router.show(.apps) }
                }
                if !dock.usingPinned {
                    Text("Tap \u{2605} on any screen or hold an app to pin your own.")
                        .font(.caption)
                        .foregroundStyle(Theme.dim)
                        .padding(.top, -4)
                }
                LazyVGrid(columns: grid, spacing: 10) {
                    ForEach(dock.items) { item in
                        AppCardTile(item: item)
                    }
                }
            }
            .task(id: AppsStore.shared.ownerKey(store: store)) { await AppsStore.shared.loadIfNeeded() }
        }
    }
}

extension View {
    /// Automatically puts a pin-to-Home star button on pushed feature screens that belong to the Apps directory.
    @ViewBuilder
    func pinAppToolbar(for destination: Destination) -> some View {
        if let app = AppCatalog.forDestination(destination) {
            self.toolbar {
                ToolbarItem(placement: .primaryAction) {
                    StarButton(
                        kind: .app,
                        id: app.id,
                        name: app.title,
                        label: FavoriteRef(id: app.id, title: app.title, subtitle: nil, image: app.symbol)
                    )
                }
            }
        } else {
            self
        }
    }
}
