import SwiftUI
import AVKit
import AVFoundation

/// Reads words aloud for the 5-year-old, who is still learning to read.
@MainActor
enum Speaker {
    private static let synth = AVSpeechSynthesizer()
    static func say(_ text: String) {
        synth.stopSpeaking(at: .immediate)
        let u = AVSpeechUtterance(string: text)
        u.rate = 0.45
        synth.speak(u)
    }
}

struct SayButton: View {
    let text: String
    var body: some View {
        Button { Speaker.say(text) } label: {
            Image(systemName: "speaker.wave.2.fill").font(.title3).padding(10).background(.white.opacity(0.25), in: Circle())
        }
        .buttonStyle(.plain)
        .accessibilityLabel("Read aloud")
    }
}

/// The house is unreachable: say it kindly.
struct KidNap: View {
    var body: some View {
        HStack(spacing: 12) {
            Text("😴").font(.system(size: 40))
            VStack(alignment: .leading) {
                Text("The house is napping").font(Theme.kidFont(20))
                Text("Your lights still work with the wall switch.").font(.subheadline).foregroundStyle(Theme.dim)
            }
        }
        .card(color: Theme.card2)
    }
}

// MARK: - Home

struct KidHomeView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    @State private var board: ChoreBoard? = AppSettings.cachedChores
    @State private var asking = false

    private var little: Bool { store.me?.style == .little }
    private var color: Color { little ? Theme.little : Theme.kid }
    private var name: String { store.me?.firstName ?? "" }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                header
                KidBedtimeCountdown()
                if !store.reachable { KidNap() }
                ForEach(kidSections) { kidSection($0) }
            }
            .screen()
        }
        .background(SkyBackdrop())
        .toolbar(.hidden, for: .navigationBar)
        .task { await loadChores() }
        .task { if store.me?.can(.tripsView) == true { await TripStore.shared.load() } }
        .refreshable { await loadChores(); await store.refreshAll(); if store.me?.can(.tripsView) == true { await TripStore.shared.load(force: true) } }
        .sheet(isPresented: $asking) { AskGrownUpSheet() }
    }

    private var header: some View {
        HStack(spacing: 12) {
            Button { router.showProfile = true } label: { Avatar(name: name, color: color, size: 46) }
            VStack(alignment: .leading, spacing: 0) {
                Text(little ? "Hi \(name)!" : greeting(name)).font(Theme.kidFont(little ? 34 : 28))
                if !little { Text(Date.now.formatted(.dateTime.weekday(.wide))).foregroundStyle(Theme.dim) }
            }
            Spacer()
            Button { router.showSearch = true } label: {
                Image(systemName: "magnifyingglass").font(little ? .title2.weight(.bold) : .title3)
                    .padding(little ? 12 : 8).background(color.opacity(0.15), in: Circle())
            }
            .foregroundStyle(color).accessibilityLabel(little ? "Find" : "Search")
            if little { SayButton(text: "Hi \(name)! You have \(board?.points ?? 0) stars.").foregroundStyle(color) }
            else { BellButton() }
        }
        .padding(.top, 12)
    }

    /// The parts of a child's Home. The house brain may put them in another order for the moment
    /// (chores after school, the room at bedtime); a child never loses one, the rest follow in the usual order.
    enum KidSection: String, CaseIterable, Identifiable {
        case rightnow, whosHome = "whos_home", playing, printer, trip, board, actions, todo, myRoom = "my_room", dinner, holiday
        var id: String { rawValue }
    }

    private var kidSections: [KidSection] {
        let defaults: [KidSection] = little ? [.rightnow, .playing, .printer, .trip, .board, .actions, .dinner] : KidSection.allCases
        guard let plan = store.home?.plan, plan.arranged, plan.home == "kid" else { return defaults }
        let first = plan.sections.filter(\.show).compactMap { KidSection(rawValue: $0.id) }.filter(defaults.contains)
        // Ones the hub left out entirely are down (an empty board would just confuse); tucked ones follow as usual.
        let listed = Set(plan.sections.map(\.id))
        return first + defaults.filter { !first.contains($0) && listed.contains($0.rawValue) }
    }

    @ViewBuilder private func kidSection(_ s: KidSection) -> some View {
        switch s {
        // Dinner and the next trip have their own cards on this screen.
        case .rightnow: RightNowSection(hide: ["my_dinner", "trip"], kid: true)
        case .whosHome: if !little { WhosHomeRow() }
        case .playing: HouseTVSection()
        case .printer: ForEach(store.home?.activePrinters ?? []) { PrinterNowCard(printer: $0, kid: true) }
        case .trip: if store.me?.can(.tripsView) == true { KidTripCard(little: little, color: color) }
        case .board: if little { littleStars } else { kidBoard }
        case .actions: if little { littleTiles } else { kidActions }
        case .todo: if !little { kidTodo }
        case .myRoom: if !little { kidRoom }
        case .dinner: if little { littleDinner } else { kidDinner }
        case .holiday: if !little { kidHoliday }
        }
    }

    // 9-year-old: words and pictures.
    @ViewBuilder private var kidBoard: some View {
        if let b = board {
            HStack(spacing: 16) {
                ZStack {
                    ProgressRing(value: b.items.isEmpty ? 0 : Double(b.doneCount) / Double(b.items.count), lineWidth: 11, color: color)
                    VStack(spacing: 0) {
                        Text("\(b.doneCount)/\(b.items.count)").font(Theme.kidFont(24))
                        Text("chores").font(.caption).foregroundStyle(Theme.dim)
                    }
                }
                .frame(width: 96, height: 96)
                VStack(alignment: .leading, spacing: 4) {
                    Text("\(b.points)").font(Theme.kidFont(32))
                    Text("points\(b.streak.map { " · \($0)-day streak" } ?? "")").foregroundStyle(Theme.dim)
                    Button("Reward shop") { router.show(.chores) }.buttonStyle(.borderedProminent).tint(color).controlSize(.small)
                }
            }
            .card()
        }
    }

    @ViewBuilder private var kidActions: some View {
        InternetChip()
        HStack(spacing: 10) {
            KidActionTile(emoji: "🙋", title: "Ask a parent", color: color) { asking = true }
            KidActionTile(emoji: "🎁", title: "Rewards", color: .orange) { router.show(.chores) }
            KidActionTile(emoji: Wx.emoji(nil), title: "Weather", color: .teal) { router.go(.weather) }
        }
    }

    @ViewBuilder private var kidTodo: some View {
        let todo = (board?.items ?? []).filter { !$0.done }
        if !todo.isEmpty {
            SectionHeader(title: "Still to do") { MoreButton("All") { router.show(.chores) } }
            ForEach(todo.prefix(3)) { c in ChoreRow(chore: c, color: color) { await done(c) } }
        }
    }

    @ViewBuilder private var kidRoom: some View {
        if let room = store.myRoom {
            SectionHeader(title: "My room") { MoreButton("More") { router.show(.myRoom) } }
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], spacing: 10) {
                ForEach((store.home?.devices(in: room) ?? []).filter { [.light, .fan].contains($0.kind) }.prefix(4)) { DeviceTile(device: $0) }
            }
        }
    }

    @ViewBuilder private var kidDinner: some View {
        if let d = store.home?.today?.dinner {
            SectionHeader("Dinner tonight")
            HStack(spacing: 12) { Text(d.emoji ?? "🍽️").font(.system(size: 40)); Text(d.title).font(Theme.kidFont(20, .semibold)) }.card()
        }
    }

    @ViewBuilder private var kidHoliday: some View {
        if let tree = store.home?.feature("tree"), tree.hidden != true {
            Button { router.go(.tree) } label: {
                Label("Light up the Christmas tree", systemImage: "tree.fill").font(Theme.kidFont(18, .semibold))
                    .frame(maxWidth: .infinity, minHeight: 56)
            }
            .buttonStyle(.borderedProminent).tint(Color(red: 0.1, green: 0.5, blue: 0.25))
        }
        if store.holidaySeason {
            Button { router.go(.holiday) } label: {
                Label("Pick tonight's light show", systemImage: "sparkles").font(Theme.kidFont(18, .semibold))
                    .frame(maxWidth: .infinity, minHeight: 56)
            }
            .buttonStyle(.borderedProminent).tint(Color(red: 0.35, green: 0.25, blue: 0.75))
        }
    }

    // 5-year-old: pictures and colour first, words second, everything can be read aloud.
    @ViewBuilder private var littleStars: some View {
        let stars = board?.points ?? 0
        HStack(spacing: 4) {
            ForEach(0..<10, id: \.self) { i in
                Image(systemName: i < min(stars, 10) ? "star.fill" : "star").font(.title2).foregroundStyle(Theme.star)
            }
        }
        .frame(maxWidth: .infinity).card()
    }

    @ViewBuilder private var littleTiles: some View {
        LazyVGrid(columns: [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)], spacing: 12) {
            BigPictureButton(emoji: "💡", title: "Lights", colors: [.orange, .red]) { router.show(.myRoom) }
            BigPictureButton(emoji: "📺", title: "Shows", colors: [.blue, .indigo]) { router.show(.watch) }
            BigPictureButton(emoji: "⭐", title: "Jobs \(board?.doneCount ?? 0)/\(board?.items.count ?? 0)", colors: [.pink, Theme.little]) { router.show(.chores) }
            BigPictureButton(emoji: "🎁", title: "Prizes", colors: [.orange, .yellow]) { router.show(.chores) }
            BigPictureButton(emoji: "🙋", title: "Ask a grown-up", colors: [.teal, .green]) { asking = true }
            BigPictureButton(emoji: "🌤️", title: "Weather", colors: [.cyan, .blue]) { router.go(.weather) }
            if let tree = store.home?.feature("tree"), tree.hidden != true {
                BigPictureButton(emoji: "🎄", title: "Tree lights", colors: [.green, Color(red: 0.05, green: 0.35, blue: 0.15)]) { router.go(.tree) }
            }
            if store.holidaySeason {
                BigPictureButton(emoji: "✨", title: "Light show", colors: [.purple, Color(red: 0.23, green: 0.16, blue: 0.56)]) { router.go(.holiday) }
            }
        }
    }

    @ViewBuilder private var littleDinner: some View {
        if let d = store.home?.today?.dinner {
            SectionHeader("Dinner")
            HStack(spacing: 12) {
                Text(d.emoji ?? "🍽️").font(.system(size: 52))
                Text(d.title).font(Theme.kidFont(22))
                Spacer()
                SayButton(text: "Dinner is \(d.title)").foregroundStyle(color)
            }
            .card()
        }
    }

    private func loadChores() async {
        if let b: ChoreBoard = await hubQuiet("chores", { try await HubClient.shared.get("/v1/chores") }) { board = b; AppSettings.cachedChores = b }
    }

    private func markDoneOffline(_ c: ChoreBoard.Chore) {
        board?.markDone(c.id); AppSettings.cachedChores = board
    }

    private func done(_ c: ChoreBoard.Chore) async {
        do {
            let sent = try await Outbox.shared.send("/v1/chores/\(c.id)/done", label: "\(c.title) (chore)")
            store.show(little ? "⭐ Great job!" : "Nice! +\(c.points ?? 0) points", sent ? nil : "It's sent when home is back")
            if little { Speaker.say("Great job!") }
            if sent { await loadChores() } else { markDoneOffline(c) }
            AppSettings.refreshSurfaces()
        } catch { store.show(error.localizedDescription, isError: true) }
    }
}

struct BigPictureButton: View {
    let emoji: String
    let title: String
    let colors: [Color]
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            VStack(spacing: 8) {
                Text(emoji).font(.system(size: 54))
                Text(title).font(Theme.kidFont(22)).foregroundStyle(.white)
            }
            .frame(maxWidth: .infinity, minHeight: 150)
            .background(LinearGradient(colors: colors, startPoint: .topLeading, endPoint: .bottomTrailing), in: RoundedRectangle(cornerRadius: 30, style: .continuous))
            .overlay(alignment: .topTrailing) { SayButton(text: title).foregroundStyle(.white).padding(8) }
        }
        .buttonStyle(.plain)
    }
}

struct ChoreRow: View {
    let chore: ChoreBoard.Chore
    let color: Color
    var big = false
    let done: () async -> Void
    @State private var tapped = false
    var body: some View {
        Button { tapped = true; Task { await done() } } label: {
            HStack(spacing: 14) {
                Text(chore.icon ?? "✅").font(.system(size: big ? 40 : 28))
                VStack(alignment: .leading, spacing: 2) {
                    Text(chore.title).font(Theme.kidFont(big ? 22 : 18, .semibold)).foregroundStyle(Theme.fg)
                        .strikethrough(chore.done && !chore.waiting)
                    if chore.waiting { Text("Waiting for a grown-up to check").font(.caption).foregroundStyle(Theme.dim) }
                    else if chore.locked { Text("Do the one before first").font(.caption).foregroundStyle(Theme.dim) }
                    else if let t = chore.time { Text(t).font(.caption).foregroundStyle(Theme.dim) }
                }
                Spacer()
                if let p = chore.points { Text("+\(p)").font(.headline).foregroundStyle(Theme.star) }
                Image(systemName: chore.locked ? "lock.fill" : chore.waiting ? "hourglass.circle.fill" : chore.done || tapped ? "checkmark.circle.fill" : "circle")
                    .font(.system(size: big ? 34 : 28)).foregroundStyle(color)
                    .symbolEffect(.bounce, value: tapped)
            }
            .card(padding: big ? 18 : 14)
        }
        .buttonStyle(.plain)
        .disabled(chore.done || chore.locked)
        .opacity(chore.locked ? 0.55 : 1)
    }
}

/// "Internet until 8:30 because chores are done", with a way to ask for more.
struct InternetChip: View {
    @Environment(HomeStore.self) private var store
    var body: some View {
        if let net = store.me?.child?.internet {
            Button {
                if !net.paused { store.askParent = .init(what: "Can I have 30 more minutes of internet?", kind: "internet") }
            } label: {
                HStack(spacing: 10) {
                    Image(systemName: net.paused ? "wifi.slash" : "wifi")
                    Text(net.paused ? "Internet is paused by a parent" : "Internet until \(net.until ?? "bedtime")\(net.reason.map { " \($0)" } ?? "")")
                        .font(.subheadline).foregroundStyle(Theme.fg)
                    Spacer()
                    if !net.paused { Text("Ask for more").font(.subheadline.weight(.semibold)).foregroundStyle(Theme.kid) }
                }
                .card(padding: 12)
            }
            .buttonStyle(.plain)
        }
    }
}

// MARK: - My Room

struct MyRoomView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    var body: some View {
        let little = store.me?.style == .little
        let room = store.myRoom
        let devices = room.map { store.home?.devices(in: $0) ?? [] } ?? []
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                if !store.reachable { KidNap() }
                LazyVGrid(columns: [GridItem(.flexible(), spacing: 12), GridItem(.flexible(), spacing: 12)], spacing: 12) {
                    ForEach(devices.filter { [.light, .fan, .switch].contains($0.kind) }) { DeviceTile(device: $0, big: true) }
                }
                ForEach(devices.filter { $0.kind == .climate }) { ClimateCard(device: $0) }
                if let tv = store.me?.child?.tvDeviceId {
                    Button { router.go(.remote(tv)) } label: {
                        Label("My TV remote", systemImage: "appletvremote.gen4").font(Theme.kidFont(20, .semibold))
                            .frame(maxWidth: .infinity, minHeight: 60)
                    }
                    .buttonStyle(.borderedProminent).tint(little ? Theme.little : Theme.kid)
                }
                if let bedtime = store.home?.modes?.first(where: { $0.id.contains("bedtime") || $0.name.lowercased().contains("bedtime") }) {
                    Button { store.perform("mode.run", target: bedtime.id, done: "Good night!") } label: {
                        Label("Bedtime", systemImage: "moon.stars.fill").font(Theme.kidFont(20, .semibold)).frame(maxWidth: .infinity, minHeight: 60)
                    }
                    .buttonStyle(.bordered).tint(.indigo)
                }
                if devices.isEmpty { EmptyCard(symbol: "lightbulb", title: "Your room isn't set up yet", detail: "Ask a parent to pick your room.") }
            }
            .padding(.top, 8).screen()
        }
        .background(Backdrop())
        .navigationTitle(room?.name ?? "My Room")
    }
}

// MARK: - Watch (rated library, built-in player, own TV)

struct KidWatchView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    @State private var items: [MediaItem] = []
    @State private var requests: [TitleRequest] = []
    @State private var picked: MediaItem?

    var body: some View {
        let little = store.me?.style == .little
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                KidBedtimeCountdown()
                SectionTile(symbol: "list.bullet.rectangle", title: little ? "What's on" : "TV guide",
                            detail: little ? "Cartoons on the TV" : "Shows and movies on your TV") { router.go(.tvGuide) }
                SentShelf(tint: little ? Theme.little : Theme.kid)
                DownloadsEntry(tint: little ? Theme.little : Theme.kid)
                YouTubeShelf(tint: little ? Theme.little : Theme.kid)
                if !items.isEmpty { SectionHeader(little ? "Movies and shows" : "Rated for you") }
                LazyVGrid(columns: [GridItem(.adaptive(minimum: little ? 150 : 120), spacing: 14)], spacing: 16) {
                    ForEach(items) { m in Poster(item: m).onTapGesture { picked = m } }
                }
                if store.me?.can(.mediaRequest) == true {
                    Button { router.go(.askMedia) } label: {
                        Label("Ask for a movie", systemImage: "hand.raised.fill").font(Theme.kidFont(18, .semibold)).frame(maxWidth: .infinity, minHeight: 54)
                    }
                    .buttonStyle(.borderedProminent).tint(little ? Theme.little : Theme.kid)
                }
                if !requests.isEmpty {
                    SectionHeader("My asks")
                    RowsCard {
                        ForEach(requests.prefix(6)) { r in
                            Button { router.go(.mediaRequest(r.id)) } label: {
                                InfoRow(r.status == "ready" ? "checkmark.circle.fill" : r.status == "downloading" ? "arrow.down.circle.fill" : "hourglass",
                                        r.title, r.statusText ?? r.status, chevron: true)
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
            .padding(.top, 8).screen()
        }
        .background(Backdrop())
        .navigationTitle(little ? "Shows" : "Watch")
        .task {
            if let l: MediaList = await hubQuiet("media/library", { try await HubClient.shared.get("/v1/media/library", ["rated": "1"]) }) { items = l.items }
            if let r: TitleRequestList = await hubQuiet("media/requests", { try await HubClient.shared.get("/v1/media/requests", ["scope": "mine"]) }) { requests = r.items }
        }
        .sheet(item: $picked) { KidPlaySheet(item: $0) }
    }
}

struct KidPlaySheet: View {
    @Environment(HomeStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    let item: MediaItem
    @State private var player: AVPlayer?

    var body: some View {
        NavigationStack {
        VStack(spacing: 18) {
            if let player {
                VideoPlayer(player: player).aspectRatio(16 / 9, contentMode: .fit).onAppear { player.play() }
            } else {
                Poster(item: item).frame(width: 160)
                Text(item.title).font(Theme.kidFont(26))
                if UIDevice.current.userInterfaceIdiom == .pad {
                    PrimaryButton(title: "Watch here", symbol: "play.fill", color: Theme.kid) { Task { await playHere() } }
                }
                if let tv = store.me?.child?.tvDeviceId, store.home?.device(tv) != nil {
                    PrimaryButton(title: "Play on my TV", symbol: "tv.fill", color: Theme.accent) {
                        if let d = store.home?.device(tv) { store.play(item, on: d) }
                        dismiss()
                    }
                }
                DownloadButton(item: item, tint: store.me?.style == .little ? Theme.little : Theme.kid)
            }
        }
        .padding(24)
        }
        .presentationDetents(player == nil ? [.medium] : [.large])
        .onDisappear { player?.pause() }
    }

    private func playHere() async {
        do {
            let s: StreamInfo = try await HubClient.shared.get("/v1/media/\(item.id)/stream")
            if let url = await HubClient.shared.resolve(s.hlsUrl) { player = AVPlayer(url: url) }
        } catch { store.show(error.localizedDescription, isError: true) }
    }
}

// MARK: - Chores and rewards

struct KidChoresView: View {
    @Environment(HomeStore.self) private var store
    @State private var board: ChoreBoard? = AppSettings.cachedChores

    var body: some View {
        let little = store.me?.style == .little
        let color = little ? Theme.little : Theme.kid
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if let b = board {
                    HStack {
                        Label("\(b.points)", systemImage: "star.fill").font(Theme.kidFont(30)).foregroundStyle(Theme.star)
                        Spacer()
                        if let s = b.streak, s > 0 { Pill(text: "🔥 \(s) days", color: color) }
                    }
                    .card()
                    ForEach(b.items) { c in ChoreRow(chore: c, color: color, big: little) { await done(c) } }
                    if let rewards = b.rewards, !rewards.isEmpty {
                        SectionHeader(little ? "Treats" : "Reward shop")
                        LazyVGrid(columns: [GridItem(.flexible(), spacing: 10), GridItem(.flexible(), spacing: 10)], spacing: 10) {
                            ForEach(rewards) { r in
                                Button { redeem(r) } label: {
                                    VStack(spacing: 6) {
                                        Text(r.icon ?? "🎁").font(.system(size: 40))
                                        Text(r.title).font(Theme.kidFont(16, .semibold)).foregroundStyle(Theme.fg).multilineTextAlignment(.center)
                                        Label("\(r.cost)", systemImage: "star.fill").font(.caption.weight(.bold)).foregroundStyle(Theme.star)
                                    }
                                    .frame(maxWidth: .infinity, minHeight: 130).card(padding: 10)
                                    .opacity(b.points >= r.cost ? 1 : 0.5)
                                }
                                .buttonStyle(.plain)
                                .disabled(b.points < r.cost)
                            }
                        }
                    }
                } else { LoadingCard() }
            }
            .padding(.top, 8).screen()
        }
        .background(Backdrop())
        .navigationTitle(little ? "Jobs" : "Chores")
        .task { await load() }
        .refreshable { await load() }
    }

    private func load() async {
        if let b: ChoreBoard = await hubQuiet("chores", { try await HubClient.shared.get("/v1/chores") }) { board = b; AppSettings.cachedChores = b }
    }

    private func markDoneOffline(_ c: ChoreBoard.Chore) {
        board?.markDone(c.id); AppSettings.cachedChores = board
    }

    private func done(_ c: ChoreBoard.Chore) async {
        do {
            let sent = try await Outbox.shared.send("/v1/chores/\(c.id)/done", label: "\(c.title) (chore)")
            if store.me?.style == .little { Speaker.say("Great job!") }
            if sent { await load() } else { markDoneOffline(c); store.show("Ticked!", "It's sent when home is back") }
            AppSettings.refreshSurfaces()
            if let b = board, !b.items.isEmpty, b.doneCount == b.items.count { CatDirector.shared.perform(.celebrate) }
        } catch { store.show(error.localizedDescription, isError: true) }
    }

    private func redeem(_ r: ChoreBoard.Reward) {
        Task {
            do {
                try await HubClient.shared.send("/v1/rewards/\(r.id)/redeem")
                store.show("Asked a parent for \(r.title)")
                await load()
            } catch { store.show(error.localizedDescription, isError: true) }
        }
    }
}

extension ChoreBoard {
    /// Ticked while offline: show it done (the hub gets it when home is back).
    mutating func markDone(_ id: String) {
        if let i = items.firstIndex(where: { $0.id == id }) { items[i].done = true }
    }
}

/// A smaller picture button for the 9-year-old's home.
struct KidActionTile: View {
    let emoji: String
    let title: String
    let color: Color
    let action: () -> Void
    var body: some View {
        Button(action: action) {
            // Emoji on top, title underneath with the tile's full width, so every title uses the same
            // font size and nothing is split mid-word ("Rewa rds") or shrunk ("Ask a par…").
            VStack(alignment: .leading, spacing: 4) {
                Text(emoji).font(.system(size: 26))
                Text(title).font(Theme.kidFont(17, .semibold)).foregroundStyle(.white)
                    .lineLimit(2).multilineTextAlignment(.leading)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(14).frame(maxWidth: .infinity, minHeight: 64)
            .background(color.gradient, in: RoundedRectangle(cornerRadius: 22, style: .continuous))
        }
        .buttonStyle(.plain)
    }
}
