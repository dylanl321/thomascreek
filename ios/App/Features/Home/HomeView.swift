import SwiftUI

/// Home for grown-ups: "is the house OK, and what do I want right now", in one screen.
struct HomeView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router

    private var me: Me? { store.me }
    private var home: HomeSnapshot? { store.home }
    @State private var showEverything = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                HeroHeader(title: greeting(me?.firstName), subtitle: dateLine, subtitleLink: home?.weather?.temp == nil ? nil : .weather, show3D: true)
                if let mode = home?.houseMode { HouseModeStrip(mode: mode) }
                if let alert = store.doorAlert { DoorAlertCard(alert: alert) }
                if let bedtime = store.tvBedtime, bedtime.state != "unlocked" { TVBedtimeCard(notice: bedtime) }
                VPNNotice()
                let arranged = layout
                ForEach(arranged.shown) { planned($0) }
                if !arranged.tucked.isEmpty {
                    if showEverything { ForEach(arranged.tucked) { planned($0) } }
                    Button(showEverything ? "Show less" : "Show everything") { withAnimation(.snappy) { showEverything.toggle() } }
                        .font(.subheadline.weight(.semibold)).frame(maxWidth: .infinity).padding(.top, 2)
                }
                if !store.reachable, store.role == .admin, !arranged.shown.contains(.status) { OfflineCard() }
                Button { router.showEditHome = true } label: {
                    Label("Edit Home", systemImage: "slider.horizontal.3").font(.subheadline.weight(.semibold))
                        .frame(maxWidth: .infinity).padding(.vertical, 12)
                }
                .buttonStyle(.plain).foregroundStyle(Theme.accent).padding(.top, 4)
                if let plan = home?.plan, plan.arranged, arrangeOn {
                    Label(plan.why.map { "Arranged for now: \($0)" } ?? "Arranged for now by Thomas Creek", systemImage: "sparkles")
                        .font(.caption).foregroundStyle(Theme.dim).frame(maxWidth: .infinity)
                }
            }
            .screen()
        }
        // Room under the last line for the floating mic, so "Arranged for now" and the last card scroll clear of it.
        .contentMargins(.bottom, 72, for: .scrollContent)
        .background(Backdrop())
        // With the navigation bar hidden nothing covers the status bar, so headings scrolled under the clock.
        .safeAreaInset(edge: .top, spacing: 0) { Color.clear.frame(height: 0).background(.bar) }
        .refreshable { await store.refreshAll(); await loadTrips(force: true) }
        .toolbar(.hidden, for: .navigationBar)
        .task { await loadTrips() }
    }

    private func loadTrips(force: Bool = false) async {
        if me?.can(.tripsView) == true { await TripStore.shared.load(force: force) }
    }

    /// What this person can see on Home, in the default order; `SettingsStore` applies their own order.
    static func sections(for me: Me?) -> [HomeSection] {
        HomeSection.allCases.filter { s in
            switch s {
            case .whosHome: true
            case .printer: me?.can(.appliances) == true
            case .kids: me?.can(.networkManage) == true
            case .cameras: me?.can(.cameras) == true
            case .holiday: me?.can(.holidayLooks) == true || me?.can(.holidayFull) == true
            case .trip: me?.can(.tripsView) == true
            case .systems: me?.can(.systems) == true
            default: true
            }
        }
    }

    private var sections: [HomeSection] { SettingsStore.shared.homeSections(default: Self.sections(for: me)) }
    private var arrangeOn: Bool { SettingsStore.shared.bool(SettingKey.homeAI, true) }

    /// The hub's arrangement when the house brain made one (and the person hasn't switched it off), else their own
    /// order. Only sections this person has and didn't hide; any the hub didn't mention keep showing.
    private var layout: (shown: [HomeSection], tucked: [HomeSection]) {
        // A safety card (oven left on, unlocked while away) shows even if they hid Right now.
        let pinned = (home?.plan?.sections ?? []).filter { $0.pinned == true }
            .compactMap { HomeSection(rawValue: $0.id) }.filter { Self.sections(for: me).contains($0) }
        let mine = pinned + sections.filter { !pinned.contains($0) }
        guard let plan = home?.plan, plan.arranged, arrangeOn else { return (mine, []) }
        let shown = plan.sections.filter(\.show).compactMap { HomeSection(rawValue: $0.id) }.filter(mine.contains)
        let tucked = plan.sections.filter { !$0.show }.compactMap { HomeSection(rawValue: $0.id) }.filter(mine.contains)
        return (shown + mine.filter { !shown.contains($0) && !tucked.contains($0) }, tucked)
    }

    /// A section, or a one-line note when the service behind it isn't answering.
    @ViewBuilder private func planned(_ s: HomeSection) -> some View {
        if let note = home?.plan?.note(s.rawValue) {
            ServiceNoteRow(title: s.title, symbol: s.symbol, note: note)
        } else {
            section(s)
        }
    }

    @ViewBuilder private func section(_ s: HomeSection) -> some View {
        switch s {
        case .whosHome: WhosHomeRow()
        case .rightNow: RightNowSection()
        case .weather: HomeWeatherCard()
        case .status:
            if !store.reachable {
                // Everyone sees the offline strip; Dylan also gets the likely cause.
                if store.role == .admin { OfflineCard() }
            } else { StatusBlock() }
        case .apps: AppsDock()
        case .favorites: FavoritesSection()
        case .modes:
            if let modes = home?.modes, !modes.isEmpty {
                SectionHeader("Modes")
                ModesRow(modes: modes)
            }
        case .kids:
            if !kids.isEmpty {
                SectionHeader(title: "Kids online") { MoreButton("Manage") { router.go(.kidNet) } }
                KidsOnlineRow(kids: kids)
            }
        case .playing:
            HouseTVSection()
            NowPlayingSection()
            UpNextStrip()
        // Printers (PR #34): `ForEach(home?.activePrinters ?? []) { PrinterNowCard(printer: $0) }`
        case .printer: ForEach(home?.activePrinters ?? []) { PrinterNowCard(printer: $0) }
        case .cameras:
            if !(home?.cameras?.isEmpty ?? true) {
                SectionHeader(title: "Recent at the cameras") { MoreButton { router.show(.house, .cameras) } }
                RecentEventsStrip(events: store.recentEvents)
            }
        case .holiday:
            if store.holidaySeason {
                SectionHeader("Tonight's show")
                HolidayHomeCard()
            }
        case .trip: NextTripCard()
        case .today: TodaySection(showWeather: !weatherOnHome)
        case .systems:
            if let sys = home?.systems {
                SectionHeader(title: "Systems") { MoreButton { router.show(.systems) } }
                SystemsStrip(systems: sys)
            }
        }
    }

    private var kids: [Person] { (home?.people ?? []).filter { $0.role == .child } }

    /// The weather row is on this Home (shown or tucked), so other cards leave the weather to it.
    private var weatherOnHome: Bool {
        let l = layout
        return (l.shown.contains(.weather) || l.tucked.contains(.weather)) && home?.weather?.temp != nil
    }

    private var dateLine: String {
        var s = Date.now.formatted(.dateTime.weekday(.wide).month(.abbreviated).day())
        if let w = home?.weather, let t = w.temp { s += " · \(Int(t.rounded()))° \(w.condition ?? "")" }
        return s
    }
}

/// Stands in for a Home section whose service is down, so the screen says why it's missing.
struct ServiceNoteRow: View {
    let title: String
    let symbol: String
    let note: String
    var body: some View {
        HStack(spacing: 12) {
            IconBadge(symbol: symbol, color: Theme.dim, size: 34)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.subheadline.weight(.semibold))
                Text(note).font(.caption).foregroundStyle(Theme.dim)
            }
            Spacer(minLength: 0)
        }
        .card()
        .accessibilityElement(children: .combine)
    }
}

// MARK: - Hero

/// The house art with the profile avatar, the 3D chip and the inbox bell over it.
/// The date and greeting sit up in the sky, under the buttons, so they never cover the house.
struct HeroHeader: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    let title: String
    let subtitle: String
    /// Where the subtitle leads when tapped (the date line carries the temperature, so Weather).
    var subtitleLink: Destination? = nil
    var show3D = false
    var height: CGFloat = 230
    @State private var art = UIImage(named: "HomeHeader")

    private var live: HomeSnapshot.Weather? { store.home?.weather.flatMap { $0.sky == nil ? nil : $0 } }

    var body: some View {
        ZStack(alignment: .topLeading) {
            HubImage(path: "/v1/assets/header", onImage: { art = $0 }) {
                Image("HomeHeader").resizable().scaledToFill()
            }
            // minWidth 0: without it the picture's own width, wider than the screen, stretched every card under it.
            .frame(height: height).frame(minWidth: 0, maxWidth: .infinity).clipped()
            .onLongPressGesture(minimumDuration: 0.7) { CatDirector.shared.perform(.briDash) }
            .overlay { if let live { HeroSky(weather: live, art: art) } }
            // A bright sky needs a little more shade under the date and the greeting.
            LinearGradient(colors: [.black.opacity(live == nil ? 0.35 : 0.45), .clear], startPoint: .top,
                           endPoint: live == nil ? .center : UnitPoint(x: 0.5, y: 0.7))
                .allowsHitTesting(false)
            VStack(alignment: .leading, spacing: 0) {
                if store.me?.dryRun == true {
                    Text("Practice mode · nothing really changes").font(.caption2.weight(.bold)).foregroundStyle(.black)
                        .padding(.horizontal, 8).padding(.vertical, 3).background(Theme.warn, in: Capsule()).padding(.bottom, 4)
                }
                Text(subtitle).font(.subheadline.weight(.medium)).foregroundStyle(.white.opacity(0.8))
                    .links(to: subtitleLink, "Weather")
                Text(title).font(.system(.title, design: .rounded, weight: .bold)).foregroundStyle(.white)
                    .lineLimit(1).minimumScaleFactor(0.6)
                    .shadow(color: .black.opacity(0.35), radius: 6, y: 1)
            }
            .padding(.horizontal, 18)
            .padding(.top, 62) // clears the avatar / 3D / bell row
        }
        .catLedge()
        .overlay(alignment: .top) {
            HStack {
                Button { router.showProfile = true } label: {
                    Avatar(name: store.me?.person.name ?? "?", color: Color(hexString: store.me?.person.color), size: 36)
                        .overlay(Circle().stroke(.white.opacity(0.5), lineWidth: 1))
                }
                .accessibilityLabel("Profile")
                Spacer()
                if show3D {
                    Button { router.show(.house, .house3D) } label: {
                        Label("View in 3D", systemImage: "cube.transparent").font(.caption.weight(.semibold))
                            .padding(.horizontal, 10).padding(.vertical, 7)
                            .background(.ultraThinMaterial, in: Capsule())
                    }
                    .foregroundStyle(.white)
                }
                SearchButton().padding(9).background(.ultraThinMaterial, in: Circle()).foregroundStyle(.white)
                BellButton().padding(9).background(.ultraThinMaterial, in: Circle()).foregroundStyle(.white)
            }
            .padding(14)
        }
        .clipShape(RoundedRectangle(cornerRadius: 26, style: .continuous))
        .padding(.top, 6)
    }
}

// MARK: - Status

/// One calm line, or the specific things that need attention with a button to fix each.
struct StatusBlock: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router

    var body: some View {
        let status = store.home?.status
        let items = status?.items ?? []
        if status?.covered == true, status?.level == "ok", items.isEmpty {
            // The "Needs you" card above already lists every problem; saying them (or "Everything's fine") again here
            // was the same news twice.
            EmptyView()
        } else if status == nil || (status?.level == "ok" && items.isEmpty) {
            HStack(spacing: 12) {
                IconBadge(symbol: "checkmark", color: Theme.accent, size: 38)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Everything's fine").font(.headline)
                    Text(status?.line ?? "Checking the house…").font(.subheadline).foregroundStyle(Theme.dim)
                }
                Spacer(minLength: 0)
            }
            .card()
        } else {
            VStack(spacing: 8) {
                if items.isEmpty, let status {
                    alertRow(.init(id: "line", level: status.level, title: status.line))
                }
                ForEach(items) { alertRow($0) }
            }
        }
    }

    private func alertRow(_ item: HomeSnapshot.StatusItem) -> some View {
        let color = Theme.level(item.level)
        let link = item.ref == nil ? Destination.forTarget(item.deviceId) : nil
        return Button {
            if let ref = item.ref, let url = URL(string: ref) { router.follow(url) }
            else if let link, router.allows(link) { router.follow(link) }
        } label: {
            HStack(spacing: 12) {
                IconBadge(symbol: item.level == "critical" ? "exclamationmark.octagon.fill" : "exclamationmark.triangle.fill", color: color, size: 38)
                VStack(alignment: .leading, spacing: 2) {
                    Text(item.title).font(.subheadline.weight(.semibold)).foregroundStyle(Theme.fg)
                    if let d = item.detail { Text(d).font(.footnote).foregroundStyle(Theme.dim) }
                }
                Spacer(minLength: 0)
                if let action = item.action {
                    Button(item.actionTitle ?? "Fix") {
                        store.perform(action, target: item.deviceId, confirm: SecureAction.reason(for: action, name: item.title))
                    }
                    .buttonStyle(.borderedProminent).tint(color).controlSize(.small)
                } else if item.ref != nil || link.map { router.allows($0) } == true {
                    Image(systemName: "chevron.right").foregroundStyle(Theme.dim)
                }
            }
            .card(color: color.opacity(0.12))
        }
        .buttonStyle(.plain)
    }
}

/// Face ID wording for Secure-tier actions; nil for everyday ones.
enum SecureAction {
    static let secure: Set<String> = ["garage.set", "lock.set", "oven.set", "network.pause", "network.grant", "camera.away"]
    static func reason(for action: String, name: String) -> String? {
        guard secure.contains(action) || action.hasPrefix("garage") || action.hasPrefix("lock") else { return nil }
        return "Confirm: \(name)"
    }
}

struct OfflineCard: View {
    @Environment(HomeStore.self) private var store
    var body: some View {
        let since = store.unreachableSince ?? store.lastUpdate
        VStack(alignment: .leading, spacing: 10) {
            HStack(spacing: 10) {
                IconBadge(symbol: "icloud.slash", color: Theme.warn, size: 38)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Can't reach home").font(.headline)
                    if let since { Text("Since \(since.formatted(date: .omitted, time: .shortened))").font(.footnote).foregroundStyle(Theme.dim) }
                }
            }
            if store.role == .admin {
                InfoRow("iphone", "This \(UIDevice.current.model) is online", "Showing what the house last reported")
                if VPN.shared.isAvailable && VPN.shared.mode != .off { InfoRow("lock.shield", color: Theme.warn, "Home tunnel isn't answering", "It connects by itself when home is back") }
                InfoRow("wifi.exclamationmark", color: Theme.warn, "Likely cause: home internet or the hub", "Light switches, the wall tablets and the Home Assistant app keep working")
            } else {
                Text("Showing what the house last said. Light switches and the wall tablets still work.")
                    .font(.subheadline).foregroundStyle(Theme.dim)
            }
        }
        .card(color: Theme.card2)
    }
}

// MARK: - Rows and tiles

struct ModesRow: View {
    @Environment(HomeStore.self) private var store
    let modes: [Mode]
    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 10) {
                ForEach(modes) { m in
                    Button { store.perform("mode.run", target: m.id, done: "\(m.name) is on") } label: {
                        VStack(spacing: 8) {
                            Image(systemName: m.symbol ?? "sparkles").font(.title3)
                                .foregroundStyle(m.active == true ? Theme.onAccent : Theme.accent)
                                .frame(width: 46, height: 46)
                                .background(m.active == true ? Theme.accent : Theme.accent.opacity(0.14), in: Circle())
                            Text(m.name).font(.caption.weight(.semibold)).foregroundStyle(Theme.fg).lineLimit(1)
                        }
                        .frame(width: 86).padding(.vertical, 12)
                        .background(Theme.card, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
                    }
                    .buttonStyle(.plain)
                    .favoriteMenu(.mode, m.id, name: m.name)
                }
            }
        }
        .scrollClipDisabled()
    }
}

struct RoomTile: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    let room: Room
    var body: some View {
        let n = store.lightsOn(in: room)
        StateTile(symbol: room.symbol ?? (n > 0 ? "lightbulb.fill" : "lightbulb"), title: room.name,
                  detail: room.summary ?? (n > 0 ? "\(n) light\(n == 1 ? "" : "s") on" : "Lights off"), on: n > 0) {
            router.go(.room(room.id))
        }
        .favoriteMenu(.room, room.id, name: room.name)
    }
}

struct KidsOnlineRow: View {
    @Environment(Router.self) private var router
    let kids: [Person]
    var body: some View {
        HStack(spacing: 10) {
            ForEach(kids) { k in
                Button { router.go(.kidNet) } label: {
                    HStack(spacing: 10) {
                        Avatar(name: k.name, color: Color(hexString: k.color), size: 34)
                        VStack(alignment: .leading, spacing: 1) {
                            Text(k.name).font(.subheadline.weight(.semibold)).foregroundStyle(Theme.fg)
                            Text(k.home == false ? "Away" : "Online").font(.caption).foregroundStyle(Theme.dim)
                        }
                        Spacer(minLength: 0)
                    }
                    .card(padding: 12)
                }
                .buttonStyle(.plain)
            }
        }
    }
}

struct HouseNowPlayingCard: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    let item: NowPlaying
    var body: some View {
        let room = store.home?.room(item.roomId)?.name
        let dev = store.home?.device(item.deviceId)
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                HubImage(path: item.artUrl) { Theme.card2 }
                    .frame(width: 54, height: 54).clipShape(RoundedRectangle(cornerRadius: 12))
                VStack(alignment: .leading, spacing: 3) {
                    Text(item.title).font(.headline).lineLimit(1)
                    Text([room, dev?.name, item.subtitle].compactMap { $0 }.joined(separator: " · ")).font(.caption).foregroundStyle(Theme.dim).lineLimit(1)
                        .links(to: item.roomId.map { .room($0) }, room)
                    if let p = item.progress { ProgressBar(value: p).frame(width: 150) }
                }
            }
            HStack(spacing: 8) {
                ChipButton(title: "", symbol: item.state == "playing" ? "pause.fill" : "play.fill") {
                    store.perform("media.command", target: item.deviceId, params: ["command": item.state == "playing" ? "pause" : "play"])
                }
                ChipButton(title: "Remote", symbol: "appletvremote.gen4") { router.show(.media, .remote(item.deviceId)) }
                if let v = item.volume { ChipButton(title: "\(Int(v))%", symbol: "hifispeaker.fill") { router.show(.media, .music) } }
                MoveToButton(from: item.deviceId, title: item.title)
            }
        }
        .card()
    }
}

/// What's on in the house: the player Home Assistant already reports, and any Thomas Creek TV
/// the hub says is playing that isn't that same set.
struct NowPlayingSection: View {
    @Environment(HomeStore.self) private var store

    var body: some View {
        let ha = (store.home?.nowPlaying ?? []).filter { item in
            !store.houseTVs.contains { $0.id == item.deviceId || $0.mediaEntity == item.deviceId }
        }
        if let first = ha.first {
            SectionHeader("Now playing", live: true)
            HouseNowPlayingCard(item: first)
        }
    }
}

struct TVMoveCard: View {
    var tv: TVPlayer
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                Image(systemName: "tv").font(.title2).foregroundStyle(Theme.accent)
                    .frame(width: 54, height: 54).background(Theme.card2, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                VStack(alignment: .leading, spacing: 3) {
                    Text(tv.playing?.title ?? tv.playing?.name ?? "Playing").font(.headline).lineLimit(1)
                    Text([tv.name, tv.watching?.name].compactMap { $0 }.joined(separator: " · "))
                        .font(.caption).foregroundStyle(Theme.dim).lineLimit(1)
                }
            }
            HStack(spacing: 8) {
                MoveToButton(from: tv.id, title: tv.playing?.title ?? tv.playing?.name ?? "It")
                ImWatchingChip(tv: tv)
            }
        }
        .card()
    }
}

/// "I'm watching": history and Continue watching on that TV follow this person (`POST /v1/tvs/{id}/watching`).
/// Hidden when the hub already names them, and for a child on a grown-up TV.
struct ImWatchingChip: View {
    @Environment(HomeStore.self) private var store
    var tv: TVPlayer
    @State private var busy = false

    private var shown: Bool {
        guard let me = store.me?.person.id, tv.watching?.personId != me else { return false }
        return store.me?.role == .child ? tv.profile == "kids" : tv.profile != "kids"
    }

    var body: some View {
        if shown {
            ChipButton(title: busy ? "Saving…" : "I'm watching", symbol: "person.crop.circle.badge.checkmark") {
                Task { await claim() }
            }
            .disabled(busy)
        }
    }

    private func claim() async {
        busy = true
        defer { busy = false }
        do {
            let who: TVWatching = try await HubClient.shared.post("/v1/tvs/\(tv.id)/watching", [:])
            if let i = store.houseTVs.firstIndex(where: { $0.id == tv.id }) { store.houseTVs[i].watching = who }
            store.show(who.line ?? "Saved", "Continue watching on \(tv.name) follows you now.")
        } catch {
            store.show("Couldn't say it's you", error.localizedDescription, isError: true)
        }
    }
}

/// One tap when there's a single other TV. More than one opens the rooms.
struct MoveToButton: View {
    @Environment(HomeStore.self) private var store
    var from: String
    var title: String
    @State private var sheet = false

    private var mine: TVPlayer? { store.houseTVs.first { $0.id == from || $0.mediaEntity == from } }
    private var others: [TVPlayer] { store.houseTVs.filter { $0.id != mine?.id } }

    var body: some View {
        if mine != nil, let only = others.count == 1 ? others.first : nil {
            ChipButton(title: "Move to \(only.name)", symbol: "arrow.right.square") {
                UIImpactFeedbackGenerator(style: .medium).impactOccurred()
                store.moveTV(from: from, to: only, title: title)
            }
        } else if mine != nil, others.count > 1 {
            ChipButton(title: "Move to…", symbol: "arrow.right.square") {
                UIImpactFeedbackGenerator(style: .soft).impactOccurred()
                sheet = true
            }
            .sheet(isPresented: $sheet) { MoveToSheet(from: from, title: title) }
        }
    }
}

/// Newest detections, newest first. Tapping one opens its clip; "See all" opens the Cameras section.
struct RecentEventsStrip: View {
    @Environment(Router.self) private var router
    @Environment(HomeStore.self) private var store
    let events: [CameraEvent]?
    var body: some View {
        if let events, !events.isEmpty {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 10) {
                    ForEach(events.prefix(12)) { e in
                        Button { router.show(.house, .cameraEvent(e.id)) } label: { EventCard(event: e).frame(width: 156) }
                            .buttonStyle(.plain)
                    }
                }
            }
            .scrollClipDisabled()
        } else if events == nil {
            LoadingCard().task { await store.loadRecentEvents() }
        } else if let err = store.recentEventsError {
            EmptyCard(symbol: "exclamationmark.triangle", title: "Couldn't load camera events", detail: err)
        } else {
            EmptyCard(symbol: "video.badge.checkmark", title: "Quiet so far today", detail: "People, cars and animals the cameras spot show up here.")
        }
    }
}

struct CameraThumb: View {
    let camera: Camera
    /// Snapshots change; a per-minute key keeps the image cache from showing an old frame.
    static func fresh(_ path: String) -> String {
        path + (path.contains("?") ? "&" : "?") + "m=\(Int(Date().timeIntervalSince1970 / 60))"
    }
    var body: some View {
        ZStack(alignment: .bottomLeading) {
            // The snapshot sits in an overlay so its pixel size never widens the tile (it fills, then clips).
            Color.clear.overlay {
                HubImage(path: camera.snapshotUrl.map { CameraThumb.fresh($0) }) {
                    LinearGradient(colors: [Theme.card2, Theme.off], startPoint: .top, endPoint: .bottom)
                        .overlay(Image(systemName: "video.fill").foregroundStyle(Theme.dim))
                }
            }
            .clipped()
            LinearGradient(colors: [.clear, .black.opacity(0.6)], startPoint: .center, endPoint: .bottom)
            HStack {
                Text(camera.name).font(.caption.weight(.semibold))
                Spacer()
                if let e = camera.event { Text(e).font(.caption2.weight(.bold)).padding(.horizontal, 6).padding(.vertical, 2).background(Theme.warn, in: Capsule()) }
            }
            .foregroundStyle(.white).padding(8)
        }
        .clipShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }
}

struct TodayCard: View {
    /// Room for "10:30 AM" at the person's text size, so times never wrap.
    @ScaledMetric(relativeTo: .subheadline) private var timeWidth: CGFloat = 70
    @Environment(Router.self) private var router
    let today: Today
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            ForEach((today.events ?? []).sorted { ($0.isAllDay ? 0 : 1, ISO.parse($0.start) ?? .distantFuture) < ($1.isAllDay ? 0 : 1, ISO.parse($1.start) ?? .distantFuture) }, id: \.stableID) { e in
                HStack(alignment: .top, spacing: 12) {
                    Text(e.isAllDay ? "All day" : clock(e.start)).font(.subheadline.monospacedDigit()).foregroundStyle(Theme.dim)
                        .lineLimit(1).minimumScaleFactor(0.7).frame(width: timeWidth, alignment: .leading)
                    VStack(alignment: .leading, spacing: 1) {
                        Text(e.title).font(.subheadline.weight(.medium))
                        if let w = e.who { Text(w).font(.caption).foregroundStyle(Theme.dim) }
                    }
                    Spacer(minLength: 0)
                }
                .padding(.vertical, 8)
                Divider().overlay(Theme.line)
            }
            if let d = today.dinner {
                Button { router.show(.family, d.recipeId.map { .recipe($0) } ?? .meals) } label: {
                    HStack(spacing: 12) {
                        Text(d.emoji ?? "🍽️").font(.system(size: 30))
                        VStack(alignment: .leading, spacing: 1) {
                            Text("Dinner").font(.caption).foregroundStyle(Theme.dim)
                            Text(d.title).font(.subheadline.weight(.semibold)).foregroundStyle(Theme.fg)
                        }
                        Spacer()
                        Image(systemName: "chevron.right").foregroundStyle(Theme.dim)
                    }
                    .padding(.top, 10)
                }
                .buttonStyle(.plain)
            }
            if (today.events ?? []).isEmpty && today.dinner == nil {
                Text("Nothing on the calendar today.").font(.subheadline).foregroundStyle(Theme.dim)
            }
        }
        .card()
    }
}

struct SystemsStrip: View {
    @Environment(Router.self) private var router
    let systems: Systems
    var body: some View {
        let pool = systems.storage?.first
        HStack(alignment: .top, spacing: 10) {
            tile("Storage", pool.map { "\(Int($0.used))%" } ?? "–", pool?.scrubPct.map { "Scrub \(Int($0))%" }, bar: pool.map { $0.used / 100 }) { router.show(.systems, .storage) }
            let apps = systems.apps
            tile("Apps", apps.flatMap { a in a.total.map { "\($0 - a.crashed)/\($0)" } } ?? "–",
                 apps.map { $0.crashed > 0 ? "\($0.crashed) crashed" : "Running" }, bad: (apps?.crashed ?? 0) > 0) { router.show(.systems, .storage) }
            tile("Internet", systems.internet.map { $0.up ? "Up" : "Down" } ?? "–",
                 systems.internet?.downMbps.map { "\(Int($0)) Mbps" }, bad: systems.internet?.up == false) { router.show(.systems) }
        }
        // Every tile as tall as the tallest (Storage has a bar, Internet may have no detail line).
        .fixedSize(horizontal: false, vertical: true)
    }

    private func tile(_ title: String, _ value: String, _ detail: String?, bar: Double? = nil, bad: Bool = false, _ action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 6) {
                Text(title).font(.caption).foregroundStyle(Theme.dim).lineLimit(1)
                Text(value).font(.title3.weight(.bold).monospacedDigit()).foregroundStyle(bad ? Theme.crit : Theme.fg)
                if let bar { ProgressBar(value: bar) }
                if let detail { Text(detail).font(.caption2).foregroundStyle(bad ? Theme.crit : Theme.dim) }
                Spacer(minLength: 0)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .card(padding: 12)
        }
        .buttonStyle(.plain)
    }
}


/// Always on Home (VPN builds): connected or not, and one button to connect or disconnect.
struct VPNNotice: View {
    @Environment(Router.self) private var router
    @Environment(HomeStore.self) private var store
    @State private var busy = false
    var body: some View {
        let vpn = VPN.shared
        let connected = vpn.status == .connected
        let working = busy || vpn.status == .connecting || vpn.status == .reasserting || vpn.status == .disconnecting
        if vpn.isAvailable {
            HStack(spacing: 12) {
                Image(systemName: connected ? "lock.shield.fill" : "lock.open")
                    .font(.title3).foregroundStyle(connected ? Theme.accent : Theme.dim)
                    .frame(width: 28)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title(vpn)).font(.subheadline.weight(.semibold))
                    Text(detail(vpn)).font(.caption).foregroundStyle(Theme.dim).lineLimit(2)
                }
                Spacer(minLength: 8)
                if working {
                    ProgressView().frame(width: 96)
                } else {
                    Button(connected ? "Disconnect" : "Connect") {
                        busy = true
                        Task {
                            defer { busy = false }
                            if connected { await vpn.disconnectNow() }
                            else {
                                do { try await vpn.connectNow() }
                                catch { store.show(error.localizedDescription, isError: true) }
                            }
                        }
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(connected ? Theme.crit : Theme.accent)
                    .controlSize(.small)
                    .frame(minWidth: 96)
                }
            }
            .padding(12)
            .background(Theme.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(connected ? Theme.accent : Theme.line, lineWidth: connected ? 1.5 : 1))
            .contentShape(Rectangle())
            .onTapGesture { router.showVPN = true }
            .task { await vpn.refreshStatus() }
            .accessibilityElement(children: .contain)
            .accessibilityLabel("VPN, \(title(vpn))")
        }
    }

    private func title(_ vpn: VPN) -> String {
        switch vpn.status {
        case .connected: "VPN connected"
        case .connecting, .reasserting: "VPN connecting…"
        case .disconnecting: "VPN disconnecting…"
        default: "VPN not connected"
        }
    }
    private func detail(_ vpn: VPN) -> String {
        if let p = vpn.problem { return p }
        if vpn.status == .connected {
            return vpn.exit == .home ? "Home · home traffic goes through the tunnel" : "Private · PIA \(vpn.regionName ?? "nearest region")"
        }
        return switch vpn.mode {
        case .off: vpn.exit == .private ? "Private · tap Connect" : (vpn.isSetUp ? "Home · tap Connect to reach home from anywhere" : "Tap Connect once at home to set it up")
        case .away: "\(vpn.exit.title) · connects by itself when you leave home Wi-Fi"
        case .always: "\(vpn.exit.title) · always on; it should connect shortly"
        }
    }
}
