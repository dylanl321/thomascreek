import SwiftUI
import Observation

/// Which entry of the hub's list (`server/hub/apps.py`) each screen is. Only the ids live here: the titles, the symbols
/// and who may see what come from `GET /v1/apps`.
enum AppCatalog {
    static func id(for d: Destination) -> String? {
        switch d {
        case .doors: "doors"
        case .cameras: "cameras"
        case .climate: "climate"
        case .house3D: "house3d"
        case .appliances: "appliances"
        case .outdoor: "outdoor"
        case .workshop: "workshop"
        case .printLibrary: "print-library"
        case .holiday: "holiday"
        case .holidayControllers: "controllers"
        case .tree: "tree"
        case .weather: "weather"
        case .leaving: "leaving"
        case .houseGuide: "house-guide"
        case .tvGuide: "guide"
        case .watch: "watch"
        case .myTeams: "teams"
        case .music: "music"
        case .intercom: "intercom"
        case .requests: "requests"
        case .ambiance: "ambiance"
        case .doorAlerts: "door-tv"
        case .channelHealth: "channel-health"
        case .recipes: "recipes"
        case .meals, .dinners: "dinners"
        case .shopping: "shopping"
        case .shopBuilder: "shop-meals"
        case .kitchen: "kitchen"
        case .feasts: "feasts"
        case .kidNet: "kids-devices"
        case .netActivity: "kids-online"
        case .kidsIPads: "kids-ipads"
        case .youtube: "youtube"
        case .bedtimes: "bedtimes"
        case .tvBedtime: "tv-bedtime"
        case .kidRatings: "ratings"
        case .chores: "chores"
        case .calendar: "calendar"
        case .today: "today"
        case .trips: "trips"
        case .inventory: "inventory"
        case .guestPasses: "guests"
        case .alertSettings: "alert-settings"
        case .routines: "routines"
        case .taste: "taste"
        case .learnedUse: "use"
        case .homeSuggestions: "suggestions"
        case .tvSetup: "tv-setup"
        case .tvFleet: "tv-fleet"
        case .pipeline: "pipeline"
        case .systems: "systems"
        case .storage: "storage"
        case .nasApps: "nas-apps"
        case .nasUpdates: "nas-updates"
        case .people: "people"
        case .vpnPool: "vpn-pool"
        case .activity: "activity"
        case .hiddenDevices: "hidden-devices"
        case .deviceNames: "devicenames"
        case .upkeep: "upkeep"
        case .houseBrain: "brain"
        case .hubWeb: "hub-web"
        default: nil
        }
    }
}

private extension AppsDirectory {
    /// "2 open" was true when the list was read, not now: each entry says what it is for instead.
    var withoutStatus: AppsDirectory {
        func plain(_ items: [AppEntry]) -> [AppEntry] {
            items.map { var e = $0; e.detail = e.about ?? ""; e.tone = "off"; return e }
        }
        return AppsDirectory(pinned: plain(pinned), frequent: plain(frequent),
                             groups: groups.map { AppGroup(id: $0.id, title: $0.title, items: plain($0.items)) },
                             dock: dock.map(plain))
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
    /// Why the last read didn't work, until one does.
    private(set) var failed: String?
    /// The copy the phone keeps (`OfflineCache`), read once per person: the list is there before the hub answers.
    @ObservationIgnored private var kept: (owner: String, directory: AppsDirectory?)?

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
        let answer = await hubQuiet("apps", { try await HubClient.shared.fetch("/v1/apps", as: AppsDirectory.self) })
        guard key == ownerKey(store: HomeStore.shared) else { return }
        guard let answer else {
            failed = "The hub didn't answer. Pull down to try again."
            return
        }
        failed = nil
        directory = answer.savedAt == nil ? answer.value : answer.value.withoutStatus
        directoryOwner = key
    }

    func loadIfNeeded() async {
        let key = ownerKey(store: HomeStore.shared)
        if directory == nil || directoryOwner != key { await load() }
    }

    private func keptDirectory(_ owner: String) -> AppsDirectory? {
        if let kept, kept.owner == owner { return kept.directory }
        // With "View as" the saved copy is this phone's own person's, not the one looked at.
        let own = HomeStore.shared.previewing == nil && HubClient.viewAs == nil
        let read = own ? HubClient.saved("/v1/apps", as: AppsDirectory.self)?.withoutStatus : nil
        kept = (owner, read)
        return read
    }

    /// The hub's list, else the one kept from last time, else an empty one.
    func current(store: HomeStore) -> AppsDirectory {
        let owner = ownerKey(store: store)
        let base = (directoryOwner == owner ? directory : nil) ?? keptDirectory(owner)
            ?? AppsDirectory(pinned: [], frequent: [], groups: [], dock: nil)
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
        return AppsDirectory(pinned: pinned, frequent: frequent, groups: groups, dock: base.dock?.compactMap { byID[$0.id] })
    }

    func allEntries(store: HomeStore) -> [AppEntry] {
        current(store: store).groups.flatMap(\.items)
    }

    func entry(_ id: String) -> AppEntry? {
        allEntries(store: HomeStore.shared).first { $0.id == id }
    }

    func title(for id: String) -> String? { entry(id)?.title }

    func symbol(for id: String) -> String? { entry(id)?.symbol }

    /// Dock items: pinned apps first (a new star shows at once), then filled up with the hub's choice.
    func dockEntries(store: HomeStore, limit: Int = 6) -> (items: [AppEntry], usingPinned: Bool) {
        let dir = current(store: store)
        // One that was only there for its star goes when the star does, without waiting for the hub's next list.
        let wasPinned = Set((directory?.pinned ?? []).map(\.id))
        let rest = (dir.dock ?? dir.frequent).filter { !$0.pinned && !wasPinned.contains($0.id) }
        return (Array((dir.pinned + rest).prefix(limit)), !dir.pinned.isEmpty)
    }

    /// The chip and the words on the Apps tab. Kept here so "All apps" can clear them.
    var filter = "all"
    var query = ""

    func showAll() { filter = "all"; query = "" }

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
    @Bindable private var apps = AppsStore.shared

    private var filter: String { apps.filter }

    var body: some View {
        let dir = apps.current(store: store)
        let q = apps.query.trimmingCharacters(in: .whitespacesAndNewlines)
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if dir.groups.isEmpty {
                    if let failed = AppsStore.shared.failed {
                        EmptyCard(symbol: "wifi.exclamationmark", title: "Couldn't load the apps", detail: failed)
                    } else {
                        ProgressView().frame(maxWidth: .infinity).padding(.vertical, 40)
                    }
                } else if q.isEmpty {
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
        .searchable(text: $apps.query, placement: .navigationBarDrawer(displayMode: .always), prompt: "Find any app or setting")
        .task(id: AppsStore.shared.ownerKey(store: store)) { await AppsStore.shared.load(force: true) }
        .refreshable {
            await store.loadHome()
            await AppsStore.shared.load(force: true)
        }
    }

    private func filterBar(_ groups: [AppGroup]) -> some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ChipButton(title: "All", active: filter == "all") { withAnimation(.snappy) { apps.filter = "all" } }
                ForEach(groups) { g in
                    ChipButton(title: g.title, active: filter == g.id) { withAnimation(.snappy) { apps.filter = g.id } }
                }
            }
        }
        .scrollClipDisabled()
    }

    private func appGrid(_ items: [AppEntry]) -> some View { AppGrid(items: items) }

    /// Every word has to be somewhere in the entry, "thermostat" in Climate's keywords too. Titles come first.
    private func matches(_ q: String, in groups: [AppGroup]) -> [AppEntry] {
        let words = q.lowercased().split(separator: " ").map(String.init)
        func has(_ text: String) -> Bool {
            let t = text.lowercased()
            return words.allSatisfy { t.contains($0) }
        }
        var byTitle: [AppEntry] = [], others: [AppEntry] = []
        for g in groups {
            for item in g.items {
                if has(item.title) { byTitle.append(item) }
                else if has([item.title, item.detail, item.about ?? "", item.keywords ?? "", g.title].joined(separator: " ")) {
                    others.append(item)
                }
            }
        }
        return byTitle + others
    }
}

/// The cards side by side, or one to a row when the text is very large.
struct AppGrid: View {
    @Environment(\.dynamicTypeSize) private var size
    let items: [AppEntry]
    var body: some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: size.isAccessibilitySize ? 280 : 155), spacing: 10)], spacing: 10) {
            ForEach(items) { AppCardTile(item: $0) }
        }
    }
}

struct AppCardTile: View {
    @Environment(Router.self) private var router
    @Environment(\.dynamicTypeSize) private var size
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
                        .lineLimit(size.isAccessibilitySize ? 3 : 2)
                        .fixedSize(horizontal: false, vertical: true)
                    Text(item.detail)
                        .font(.caption)
                        .foregroundStyle(item.tone == "warn" ? Theme.warn : Theme.dim)
                        .lineLimit(size.isAccessibilitySize ? 2 : 1)
                }
            }
            .frame(maxWidth: .infinity, minHeight: 100, alignment: .topLeading)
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

    var body: some View {
        let dock = AppsStore.shared.dockEntries(store: store, limit: 6)
        // The empty stack stays in place while the first list is on its way: its task is what asks for it.
        VStack(alignment: .leading, spacing: 8) {
            if !dock.items.isEmpty {
                SectionHeader(title: "Apps") {
                    MoreButton("All apps") { router.showAllApps() }
                }
                if !dock.usingPinned {
                    Text("Tap \u{2605} on any screen or hold an app to pin your own.")
                        .font(.caption)
                        .foregroundStyle(Theme.dim)
                        .padding(.top, -4)
                }
                AppGrid(items: dock.items)
            }
        }
        .task(id: AppsStore.shared.ownerKey(store: store)) { await AppsStore.shared.loadIfNeeded() }
    }
}

extension View {
    /// Automatically puts a pin-to-Home star button on pushed feature screens that belong to the Apps directory.
    func pinAppToolbar(for destination: Destination) -> some View { modifier(PinAppToolbar(id: AppCatalog.id(for: destination))) }
}

/// The star shows once the hub's list has the screen for this person. The screen itself stays the same view meanwhile.
private struct PinAppToolbar: ViewModifier {
    let id: String?

    func body(content: Content) -> some View {
        let app = id.flatMap { AppsStore.shared.entry($0) }
        content.toolbar {
            if let app {
                ToolbarItem(placement: .primaryAction) {
                    StarButton(
                        kind: .app,
                        id: app.id,
                        name: app.title,
                        label: FavoriteRef(id: app.id, title: app.title, subtitle: nil, image: app.symbol)
                    )
                }
            }
        }
    }
}
