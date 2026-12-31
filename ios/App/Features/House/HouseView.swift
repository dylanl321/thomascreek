import SwiftUI
import WebKit
import AVKit

/// Floors and rooms, plus the whole-house sections (climate, doors, cameras, appliances, holiday lights).
struct HouseView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if NowLayout.on {
                    NowAskBar()
                    // The house model doubles as the map of Places until rooms carry floor-plan shapes.
                    Button { router.go(.house3D) } label: {
                        Label("See the house", systemImage: "cube.transparent").font(.subheadline.weight(.semibold))
                            .frame(maxWidth: .infinity).padding(.vertical, 12)
                            .background(Theme.card, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                    }
                    .buttonStyle(.plain).foregroundStyle(Theme.accent)
                    PlacesNow()
                }
                dollhouse
                sections
                if store.me?.can(.climateAll) == true, !thermostats.isEmpty {
                    SectionHeader("Thermostats", live: true)
                    LazyVGrid(columns: grid, spacing: 10) {
                        ForEach(thermostats) { DeviceTile(device: $0) }
                    }
                }
                ForEach(store.home?.roomSections ?? []) { section in
                    if section.needsTitle { SectionHeader(section.title, live: true) }
                    LazyVGrid(columns: grid, spacing: 10) {
                        ForEach(section.tiles) { tile in
                            switch tile {
                            case .room(let r): RoomTile(room: r)
                            case .group(let g): RoomGroupTile(group: g)
                            }
                        }
                    }
                }
                if store.home == nil { LoadingCard() }
            }
            .screen()
        }
        .background(Backdrop())
        .navigationTitle(NowLayout.on ? "Places" : "House")
        .topBar()
        .refreshable { await store.loadHome(); await DollhouseStore.shared.sync() }
        .task { await DollhouseStore.shared.sync(quietly: true) }
    }

    /// Every room with a model, in one row that scrolls sideways: a whole house of them would push the rest off the screen.
    /// Rooms the hub groups (the basement) are one tile here too; their models are on the group's page.
    private var dollhouse: some View {
        VStack(alignment: .leading, spacing: 8) {
            SectionHeader("In 3D", live: true)
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 10) {
                    ForEach(DollhouseCatalog.rooms.filter { store.home?.group(ofModel: $0.id, room: $0.mapping.roomId) == nil }) { room in
                        DollhouseTile(room: room)
                    }
                    ForEach(store.home?.groups ?? []) { group in
                        let count = DollhouseCatalog.rooms(in: group, store.home).count
                        if count > 0 {
                            SectionTile(symbol: group.symbol ?? "stairs", title: group.name, detail: "\(count) view\(count == 1 ? "" : "s")") {
                                router.go(.roomGroup(group.id))
                            }
                            .frame(width: 124)
                        }
                    }
                }
            }
        }
    }

    private var grid: [GridItem] { [GridItem(.adaptive(minimum: 150), spacing: 10)] }

    private var sections: some View {
        let me = store.me
        let h = store.home
        return LazyVGrid(columns: [GridItem(.adaptive(minimum: 104), spacing: 10)], spacing: 10) {
            if me?.can(.climateAll) == true, !(h?.devices(kind: .climate).isEmpty ?? true) {
                SectionTile(symbol: "thermometer.medium", title: "Climate", detail: climateLine) { router.go(.climate) }
            }
            if me?.can(.doors) == true {
                SectionTile(symbol: "door.garage.closed", title: "Doors", detail: doorsLine, alert: doorsOpen > 0, asset: "tc.garage") { router.go(.doors) }
            }
            if me?.can(.cameras) == true, !(h?.cameras?.isEmpty ?? true) {
                SectionTile(symbol: "video.fill", title: "Cameras", detail: "\(h?.cameras?.count ?? 0) live") { router.go(.cameras) }
            }
            if me?.can(.appliances) == true {
                SectionTile(symbol: "washer.fill", title: "Appliances", detail: appliancesLine) { router.go(.appliances) }
            }
            if me?.can(.holidayLooks) == true || me?.can(.holidayFull) == true {
                SectionTile(symbol: "sparkles", title: "Holiday lights", detail: AppSettings.cachedStatus?.headline ?? "Show", asset: "tc.lights") { router.go(.holiday) }
            }
            if let tree = h?.feature("tree"), tree.hidden != true {
                SectionTile(symbol: "tree.fill", title: tree.title ?? "Christmas tree", detail: tree.detail ?? "Lights") { router.go(.tree) }
            }
            if let guide = h?.feature("house_guide"), guide.hidden != true {
                SectionTile(symbol: "book.pages.fill", title: guide.title ?? "House guide", detail: guide.detail ?? "How the house works") { router.go(.houseGuide("")) }
            }
            if !(h?.devices(kind: .valve).isEmpty ?? true) {
                SectionTile(symbol: "drop.fill", title: "Outdoor", detail: "Irrigation") { router.go(.outdoor) }
            }
            if !(h?.printers?.isEmpty ?? true), h?.shows("workshop") ?? true {
                SectionTile(symbol: "printer.fill", title: "Workshop", detail: h?.feature("workshop")?.isSetup == true ? (h?.feature("workshop")?.detail ?? "Not set up") : printersLine,
                            alert: h?.feature("workshop")?.isSetup == true) { router.go(.workshop) }
            }
            if me?.can(.homeLayout) == true {
                SectionTile(symbol: "eye.slash", title: "Hidden devices", detail: "Clean up, set up rooms") { router.go(.hiddenDevices) }
            }
        }
    }

    /// Each thermostat on House itself; a tap opens its history with the controls on top.
    private var thermostats: [DeviceItem] {
        (store.home?.devices(kind: .climate) ?? []).filter { $0.available != false && $0["available"]?.bool != false }
    }

    private var climateLine: String {
        let temps = (store.home?.devices(kind: .climate) ?? []).filter { ($0.available != false && $0["available"]?.bool != false) }.compactMap { $0["currentTemp"]?.double }
        guard !temps.isEmpty else { return "–" }
        return "\(Int((temps.reduce(0, +) / Double(temps.count)).rounded()))° inside"
    }
    private var doorsOpen: Int {
        (store.home?.devices(kind: .garage) ?? []).filter { $0["open"]?.bool == true }.count
            + (store.home?.devices(kind: .lock) ?? []).filter { $0.isAvailable && $0["locked"]?.bool == false }.count
    }
    /// A door that doesn't answer isn't known to be closed.
    private var doorsSilent: Int {
        ((store.home?.devices(kind: .garage) ?? []) + (store.home?.devices(kind: .lock) ?? [])).filter { !$0.isAvailable }.count
    }
    private var doorsLine: String {
        if doorsOpen > 0 { return "\(doorsOpen) open" }
        return doorsSilent > 0 ? "\(doorsSilent) not answering" : "All closed"
    }
    private var appliancesLine: String {
        let list = store.home?.appliances ?? []
        if let open = list.first(where: { $0.doorOpen == true }) { return "\(open.name) door open" }
        let on = list.filter { $0.running == true }.count
            + (store.home?.devices(kind: .shower) ?? []).filter(\.isOn).count
        if on > 0 { return "\(on) running" }
        if list.isEmpty { return "None yet" }
        return list.allSatisfy { !$0.isAvailable } ? "Not connected" : "All off"
    }
    private var printersLine: String {
        let list = store.home?.printers ?? []
        if let p = list.first(where: { $0.state == "printing" }), let pct = p.job?.progress { return "\(p.job?.name ?? p.name) · \(pct)%" }
        if list.contains(where: { $0.state == "done" }) { return "Print done" }
        if list.contains(where: { $0.state == "paused" }) { return "Paused" }
        return list.allSatisfy { $0.online == false } ? "Offline" : "Ready"
    }
}

/// One 3D room in a row of them.
struct DollhouseTile: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    let room: DollhouseRoom
    /// The page's own name ("Basement"), left off a title that starts with it: "Basement Bathroom" and "Basement Bedroom"
    /// were both cut to "Basement B…".
    var within: String? = nil

    var body: some View {
        SectionTile(symbol: room.symbol, title: room.title.dropping(places: [within ?? ""]), detail: detail) { router.go(.dollhouse(room.id)) }
            .frame(width: 124)
    }

    /// Lights the dollhouse knows about, from the live snapshot. The tile is only there for rooms in the catalog.
    private var detail: String {
        let ids = room.devices.devices.flatMap { room.entities(for: $0.name).compactMap(\.id) }
        let devices = ids.compactMap { store.home?.device($0) }
        guard !devices.isEmpty else { return "Model" }
        let on = devices.filter(\.isOn).count
        return on == 0 ? "All off" : "\(on) on"
    }
}

struct SectionTile: View {
    let symbol: String
    let title: String
    let detail: String
    var alert = false
    /// A Thomas Creek glyph from the asset catalog (drawn from the house), used instead of the SF Symbol when set.
    var asset: String? = nil
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 8) {
                Group {
                    if let asset { Image(asset).resizable().scaledToFit().frame(width: 24, height: 24) }
                    else { Image(systemName: symbol).font(.title3) }
                }
                .foregroundStyle(alert ? Theme.warn : Theme.accent)
                .accessibilityHidden(true)   // the title says what the tile is
                VStack(alignment: .leading, spacing: 1) {
                    Text(title).font(.subheadline.weight(.semibold)).foregroundStyle(Theme.fg).lineLimit(1)
                    Text(detail).font(.caption).foregroundStyle(alert ? Theme.warn : Theme.dim).lineLimit(1)
                }
            }
            .frame(maxWidth: .infinity, minHeight: 80, alignment: .leading)
            .card(padding: 12)
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Room

/// Rooms and groups show all their tiles, but only actionable lights set the button's direction and targets.
struct RoomLightsButton: View {
    @Environment(HomeStore.self) private var store
    let devices: [DeviceItem]

    var body: some View {
        let lights = devices.filter(\.canSetRoomLight)
        if !lights.isEmpty {
            let turnOn = !lights.contains(where: \.isOn)
            Button(turnOn ? "Lights on" : "Lights off") {
                store.performBatch("light.set", items: lights.map { light in
                    (target: light.id, params: ["on": turnOn] as [String: Any],
                     optimistic: { (d: inout DeviceItem) in d.state["on"] = .bool(turnOn) })
                })
            }
        }
    }
}

struct RoomDetailView: View {
    @Environment(HomeStore.self) private var store
    let roomID: String

    var body: some View {
        let room = store.home?.room(roomID)
        let devices = room.map { store.home?.devices(in: $0) ?? [] } ?? []
        let lights = devices.filter { [.light, .fan, .switch].contains($0.kind) }
        let climate = devices.filter { $0.kind == .climate && ($0.available != false && $0["available"]?.bool != false) }
        let media = devices.filter { [.media, .speaker].contains($0.kind) }
        let other = devices.filter { ![.light, .fan, .switch, .climate, .media, .speaker, .camera, .select].contains($0.kind) }
        let scenes = room?.scenes ?? []
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if !scenes.isEmpty {
                    SectionHeader("Scenes")
                    RoomScenesRow(scenes: scenes)
                }
                if !lights.isEmpty {
                    SectionHeader(title: "Lights", live: true) {
                        RoomLightsButton(devices: lights).font(.subheadline.weight(.medium))
                    }
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), spacing: 10)], spacing: 10) {
                        ForEach(lights) { DeviceTile(device: $0, places: [room?.name ?? ""]) }
                    }
                }
                ForEach(climate) { d in
                    SectionHeader("Climate")
                    ClimateCard(device: d)
                }
                if !media.isEmpty {
                    SectionHeader("TV and music")
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), spacing: 10)], spacing: 10) {
                        ForEach(media) { DeviceTile(device: $0) }
                    }
                }
                if !other.isEmpty {
                    SectionHeader("Also here")
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 150), spacing: 10)], spacing: 10) {
                        ForEach(other) { DeviceTile(device: $0) }
                    }
                }
                if devices.isEmpty && scenes.isEmpty { EmptyCard(symbol: "lightbulb.slash", title: "Nothing to control here yet") }
            }
            .screen()
        }
        .background(Backdrop())
        .navigationTitle(room?.name ?? "Room")
        .toolbar {
            if let room {
                ToolbarItem(placement: .primaryAction) { StarButton(kind: .room, id: room.id, name: room.name) }
                if store.me?.can(.homeLayout) == true {
                    ToolbarItem(placement: .primaryAction) {
                        Button("Edit") { Router.shared.go(.roomEdit(room.id)) }
                    }
                }
            }
        }
    }
}

// MARK: - Climate, doors, lists

struct ClimateView: View {
    @Environment(HomeStore.self) private var store
    @State private var steaming: DeviceItem?
    var body: some View {
        ScrollView {
            VStack(spacing: 12) {
                OutsideNowRow()
                ForEach((store.home?.devices(kind: .climate) ?? []).filter { ($0.available != false && $0["available"]?.bool != false) }) { ClimateCard(device: $0) }
                ForEach(store.home?.devices(kind: .shower) ?? []) { s in
                    HStack {
                        VStack(alignment: .leading, spacing: 2) {
                            Label(s.name, systemImage: "shower.fill").font(.headline)
                            Text(DeviceSymbols.value(s)).font(.subheadline).foregroundStyle(Theme.dim)
                        }
                        Spacer()
                        if s.isOn {
                            Button("Stop") { store.steam(s, minutes: nil) }.buttonStyle(.bordered)
                        } else {
                            Button("Preheat") { steaming = s }.buttonStyle(.borderedProminent).disabled(!s.isAvailable)
                        }
                    }
                    .card()
                }
            }
            .padding(.top, 8).screen()
        }
        .background(Backdrop())
        .navigationTitle("Climate")
        .steamLengths($steaming)
    }
}

struct DoorsView: View {
    @Environment(HomeStore.self) private var store
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                let garages = store.home?.devices(kind: .garage) ?? []
                let locks = store.home?.devices(kind: .lock) ?? []
                if !garages.isEmpty {
                    SectionHeader("Garage", live: true)
                    LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], spacing: 10) {
                        ForEach(garages) { DeviceTile(device: $0, big: true) }
                    }
                    let remote = garages.compactMap { g in RemoteLock(g).map { (g, $0) } }
                    if !remote.isEmpty {
                        SectionHeader("Remote locks")
                        ForEach(remote, id: \.0.id) { RemoteLockRow(garage: $0.0, lock: $0.1) }
                    }
                }
                if !locks.isEmpty {
                    SectionHeader("Locks", live: true)
                    LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], spacing: 10) {
                        ForEach(locks) { DeviceTile(device: $0, big: true) }
                    }
                }
                Text("Opening or unlocking asks for Face ID every time.").font(.footnote).foregroundStyle(Theme.dim).padding(.horizontal, 4)
                if let me = store.me, me.canReadDoorHistory {
                    SectionHeader("Recent")
                    DoorHistory().id(me.person.id)
                }
            }
            .screen()
        }
        .background(Backdrop())
        .navigationTitle("Doors")
    }
}

struct DoorHistory: View {
    @State private var history = ScreenLoad<ActivityList>()

    var body: some View {
        VStack(spacing: 10) {
            if let failure = history.failure {
                LoadFailureNote(message: failure) { await load() }
            }
            if let items = history.value?.items, !items.isEmpty {
                RowsCard {
                    ForEach(items.prefix(8)) { e in
                        InfoRow("clock", e.what, [e.who, e.date.formatted(date: .omitted, time: .shortened)].compactMap { $0 }.joined(separator: " · "))
                    }
                }
            } else if history.confirmed {
                EmptyCard(symbol: "clock", title: "No recent door activity")
            } else if history.failure == nil { LoadingCard() }
        }
        .task { await load() }
    }

    private func load() async {
        let id = history.begin("doors")
        let got = await screenRead {
            try await HubClient.shared.fetch("/v1/activity", ["category": "doors", "limit": "8"], as: ActivityList.self)
        }
        guard !Task.isCancelled else { return }
        history.finish(id, got.value, failure: got.failure, keepPrevious: got.keepPrevious)
    }
}

struct DeviceListView: View {
    @Environment(HomeStore.self) private var store
    let title: String
    let kinds: [DeviceKind]
    var body: some View {
        ScrollView {
            let items = (store.home?.devices ?? []).filter { kinds.contains($0.kind) }
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 160), spacing: 10)], spacing: 10) {
                ForEach(items) { DeviceTile(device: $0) }
            }
            .padding(.top, 8).screen()
            if items.isEmpty { EmptyCard(symbol: "square.dashed", title: "Nothing here yet", detail: "The hub adds these when their connector is set up.").screen() }
        }
        .background(Backdrop())
        .navigationTitle(title)
    }
}

struct IdentifiedPath: Identifiable { let path: String; var id: String { path } }

/// Event clips come from the hub with the bearer token over the pinned connection, so download first, then play.
struct ClipPlayer: View {
    let path: String
    @State private var player: AVPlayer?
    @State private var failed = false
    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            if let player { VideoPlayer(player: player).onAppear { player.play() } }
            else if failed { Text("Couldn't load the clip.").foregroundStyle(.white) }
            else { ProgressView().tint(.white) }
        }
        .task {
            do {
                let req = try await HubClient.shared.authorizedRequest(path)
                let (tmp, resp) = try await HubClient.streamSession.download(for: req)
                guard (resp as? HTTPURLResponse)?.statusCode == 200 else { failed = true; return }
                let dest = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".mp4")
                try FileManager.default.moveItem(at: tmp, to: dest)
                player = AVPlayer(url: dest)
            } catch { failed = true }
        }
        .onDisappear { player?.pause() }
    }
}

/// A web page the hub or camera server provides (WebRTC player, the show player's 3D page and manager).
/// It trusts the hub's self-signed certificate only when it matches the pinned key.
struct WebPlayer: UIViewRepresentable {
    let url: URL
    var reload = 0
    var onPicture: ((Bool) -> Void)?

    func makeUIView(context: Context) -> WKWebView {
        let cfg = WKWebViewConfiguration()
        cfg.allowsInlineMediaPlayback = true
        cfg.mediaTypesRequiringUserActionForPlayback = []
        if let onPicture {
            context.coordinator.onPicture = onPicture
            cfg.userContentController.add(context.coordinator, contentWorld: .defaultClient, name: "picture")
            cfg.userContentController.addUserScript(WKUserScript(source: Self.pictureEvents,
                injectionTime: .atDocumentStart, forMainFrameOnly: true, in: .defaultClient))
        }
        let w = WKWebView(frame: .zero, configuration: cfg)
        w.navigationDelegate = context.coordinator
        w.isOpaque = false; w.backgroundColor = .black; w.scrollView.backgroundColor = .black
        w.scrollView.isScrollEnabled = false
        w.load(URLRequest(url: url))
        context.coordinator.reload = reload
        return w
    }
    func updateUIView(_ w: WKWebView, context: Context) {
        if context.coordinator.reload != reload { context.coordinator.reload = reload; w.load(URLRequest(url: url)) }
    }
    func makeCoordinator() -> Coordinator { Coordinator() }

    // Observe only the hub player's video and MJPEG fallback. No page contents or addresses leave WebKit.
    private static let pictureEvents = """
    const picture = ok => window.webkit.messageHandlers.picture.postMessage(ok);
    document.addEventListener('playing', ({target: v}) => {
        if (v instanceof HTMLVideoElement && v.videoWidth > 0 && v.readyState >= 2) picture(true);
    }, true);
    document.addEventListener('load', ({target: i}) => {
        if (i instanceof HTMLImageElement && i.naturalWidth > 0) picture(true);
    }, true);
    document.addEventListener('error', ({target: i}) => {
        if (i instanceof HTMLImageElement) picture(false);
    }, true);
    """

    final class Coordinator: NSObject, WKNavigationDelegate, WKScriptMessageHandler {
        var reload = 0
        var onPicture: ((Bool) -> Void)?

        func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
            if message.frameInfo.isMainFrame, let ready = message.body as? Bool { onPicture?(ready) }
        }

        func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
            onPicture?(false)
        }

        func webView(_ webView: WKWebView, didFail navigation: WKNavigation!, withError error: Error) {
            onPicture?(false)
        }

        func webView(_ webView: WKWebView, didReceive challenge: URLAuthenticationChallenge,
                     completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
            let (d, c) = HubPinning.evaluate(challenge)
            completionHandler(d, c)
        }
    }
}
