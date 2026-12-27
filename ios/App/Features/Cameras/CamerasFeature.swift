import SwiftUI

// MARK: - Cameras section (Frigate only)

/// Events first: what the cameras saw, newest at the top, with last night's note on top and a search box that
/// takes plain words ("when did the package arrive"); the hub answers both (hub/camerasense.py). The second tab
/// is the camera grid, where very wide cameras get a full-width row at their real shape instead of a squashed tile.
struct CamerasView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    enum Tab: String, CaseIterable { case events = "Events", cameras = "Cameras" }
    @State private var tab: Tab = .events
    @State private var cameras: [Camera]?
    @State private var events: [CameraEvent]?
    @State private var nextBefore: String?
    @State private var cameraFilter: String?
    @State private var kindFilter: String?
    @State private var dayFilter: CameraDays.Day?
    @State private var days: [CameraDays.Day]?
    @State private var loadingMore = false
    @State private var loadError: String?
    @State private var query = ""
    @State private var found: CameraSearch?
    @State private var searching = false
    @State private var searchError: String?
    @State private var overnight: CameraOvernight?

    private var allCameras: [Camera] { cameras ?? store.home?.cameras ?? [] }
    static let kinds: [(id: String, title: String, symbol: String)] = [
        ("person", "People", "figure.walk"), ("car", "Cars", "car.fill"),
        ("package", "Packages", "shippingbox.fill"), ("animal", "Animals", "pawprint.fill")]
    static let suggestions = ["Packages today", "Who came by last night", "Cars in the driveway yesterday",
                              "How many people this week"]

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Picker("View", selection: $tab) {
                    ForEach(Tab.allCases, id: \.self) { Text($0.rawValue).tag($0) }
                }
                .pickerStyle(.segmented)
                switch tab {
                case .events: eventsFeed
                case .cameras: CameraGrid(cameras: allCameras)
                }
            }
            .padding(.top, 8).screen()
        }
        .background(Backdrop())
        .navigationTitle("Cameras")
        .catsStayAway()
        .searchable(text: $query, prompt: "Ask the cameras, like “when did the package arrive”")
        .onSubmit(of: .search) { tab = .events; Task { await search() } }
        .onChange(of: query) { _, q in if q.trimmingCharacters(in: .whitespaces).isEmpty { found = nil; searchError = nil } }
        .refreshable { await reload() }
        .task { await loadOvernight() }
        .task(id: cameraFilter ?? "") { await loadDays() }
        .task { if let list: CameraList = await hubQuiet("camera list", { try await HubClient.shared.get("/v1/cameras") }) { cameras = list.cameras } }
        .task(id: "\(cameraFilter ?? "")|\(kindFilter ?? "")|\(dayFilter?.day ?? "")") { await loadEvents(reset: true) }
        .onChange(of: store.recentEvents?.first?.id) { _, _ in
            // A new detection arrived over the live stream; show it at the top when it matches the filters.
            guard let e = store.recentEvents?.first, matches(e), events?.contains(where: { $0.id == e.id }) == false else { return }
            events?.insert(e, at: 0)
        }
    }

    @ViewBuilder private var eventsFeed: some View {
        if searching {
            LoadingCard()
        } else if let searchError {
            EmptyCard(symbol: "exclamationmark.triangle", title: "Couldn't search the cameras", detail: searchError)
        } else if let found {
            searchResults(found)
        } else {
            if dayFilter == nil, let overnight, overnight.summary != nil { OvernightCard(note: overnight) }
            if query.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(Self.suggestions, id: \.self) { q in
                            ChipButton(title: q, symbol: "sparkle.magnifyingglass") { query = q; Task { await search() } }
                        }
                    }
                }
                .scrollClipDisabled()
            }
            browseFeed
        }
    }

    @ViewBuilder private func searchResults(_ found: CameraSearch) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "sparkle.magnifyingglass").font(.title3).foregroundStyle(Theme.accent)
            VStack(alignment: .leading, spacing: 4) {
                Text(found.answer).font(.body.weight(.semibold))
                Button("Show all events") { query = ""; self.found = nil }.font(.footnote)
            }
        }
        .card()
        if !found.items.isEmpty {
            LazyVGrid(columns: [GridItem(.adaptive(minimum: 160), spacing: 10)], spacing: 10) {
                ForEach(found.items) { e in
                    Button { router.go(.cameraEvent(e.id)) } label: { EventCard(event: e) }.buttonStyle(.plain)
                }
            }
        }
    }

    @ViewBuilder private var browseFeed: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                Menu {
                    Button("All cameras") { cameraFilter = nil }
                    ForEach(allCameras) { c in Button(c.name) { cameraFilter = c.id } }
                } label: { FilterPill(title: allCameras.first { $0.id == cameraFilter }?.name ?? "All cameras", active: cameraFilter != nil) }
                ChipButton(title: "Everything", active: kindFilter == nil) { kindFilter = nil }
                ForEach(Self.kinds, id: \.id) { k in
                    ChipButton(title: k.title, symbol: k.symbol, active: kindFilter == k.id) {
                        kindFilter = kindFilter == k.id ? nil : k.id
                    }
                }
            }
        }
        .scrollClipDisabled()
        if let days, !days.isEmpty {
            DayStrip(days: days, kind: kindFilter, selected: $dayFilter)
        }
        if let events {
            if let loadError, events.isEmpty {
                EmptyCard(symbol: "exclamationmark.triangle", title: "Couldn't load camera events", detail: loadError)
            } else if events.isEmpty {
                EmptyCard(symbol: "video.badge.checkmark", title: "Nothing spotted",
                          detail: "When the cameras see a person, car or animal it shows up here.")
            } else {
                if dayFilter != nil {
                    Text("\(events.count)\(nextBefore != nil ? "+" : "") on this day").font(.footnote).foregroundStyle(Theme.dim)
                }
                ForEach(groupedByDay(events), id: \.0) { day, items in
                    SectionHeader(day)
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 160), spacing: 10)], spacing: 10) {
                        ForEach(items) { e in
                            Button { router.go(.cameraEvent(e.id)) } label: { EventCard(event: e, showCamera: cameraFilter == nil) }
                                .buttonStyle(.plain)
                                .onAppear { if e.id == events.last?.id { Task { await loadEvents(reset: false) } } }
                        }
                    }
                }
                if loadingMore { ProgressView().frame(maxWidth: .infinity).padding() }
            }
        } else { LoadingCard() }
    }

    private func matches(_ e: CameraEvent) -> Bool {
        dayFilter == nil && (cameraFilter == nil || e.camera == cameraFilter)
            && (kindFilter == nil || CameraEvent.kind(of: e.label) == kindFilter)
    }

    private func loadDays() async {
        var q: [String: String] = [:]
        if let cameraFilter { q["camera"] = cameraFilter }
        days = (await hubQuiet("camera days") { try await HubClient.shared.get("/v1/cameras/days", q, as: CameraDays.self) })?.days
        if let d = dayFilter, days?.contains(where: { $0.day == d.day }) != true { dayFilter = nil }
    }

    private func search() async {
        let q = query.trimmingCharacters(in: .whitespaces)
        guard !q.isEmpty else { return }
        searching = true
        defer { searching = false }
        let got = await hubLoad { try await HubClient.shared.get("/v1/cameras/search", ["q": q], as: CameraSearch.self) }
        found = got.value
        searchError = got.value == nil ? (got.failure ?? "The hub didn't answer. Try again in a moment.") : nil
    }

    private func loadOvernight() async {
        overnight = await hubQuiet("overnight cameras") { try await HubClient.shared.get("/v1/cameras/overnight", as: CameraOvernight.self) }
    }

    private func reload() async {
        await loadOvernight()
        if let list: CameraList = await hubQuiet("camera list", { try await HubClient.shared.get("/v1/cameras") }) { cameras = list.cameras }
        await loadEvents(reset: true)
    }

    private func loadEvents(reset: Bool) async {
        if !reset { guard nextBefore != nil, !loadingMore else { return }; loadingMore = true }
        defer { loadingMore = false }
        var q = ["limit": "40"]
        if let cameraFilter { q["camera"] = cameraFilter }
        if let kindFilter { q["kind"] = kindFilter }
        if let start = dayFilter?.date {
            q["after"] = String(Int(start.timeIntervalSince1970))
            if reset, let end = Calendar.current.date(byAdding: .day, value: 1, to: start) {
                q["before"] = String(Int(end.timeIntervalSince1970))
            }
        }
        if !reset, let nextBefore { q["before"] = nextBefore }
        let page: CameraEvents
        do { page = try await HubClient.shared.get("/v1/cameras/events", q); loadError = nil }
        catch { loadError = error.localizedDescription; if reset { events = [] }; return }
        events = reset ? page.items : (events ?? []) + page.items.filter { n in !(events ?? []).contains { $0.id == n.id } }
        nextBefore = page.nextBefore
    }
}

func groupedByDay(_ events: [CameraEvent]) -> [(String, [CameraEvent])] {
    let cal = Calendar.current
    var out: [(String, [CameraEvent])] = []
    for e in events {
        let d = e.date
        let key = cal.isDateInToday(d) ? "Today" : cal.isDateInYesterday(d) ? "Yesterday"
            : d.formatted(.dateTime.weekday(.wide).month().day())
        if let i = out.firstIndex(where: { $0.0 == key }) { out[i].1.append(e) } else { out.append((key, [e])) }
    }
    return out
}

struct FilterPill: View {
    let title: String
    let active: Bool
    var body: some View {
        HStack(spacing: 4) { Text(title); Image(systemName: "chevron.down").font(.caption2.weight(.bold)) }
            .font(.subheadline.weight(.semibold))
            .padding(.horizontal, 12).frame(minHeight: 36)
            .foregroundStyle(active ? Theme.onAccent : Theme.fg)
            .background(active ? Theme.accent : Theme.card2, in: Capsule())
    }
}

/// A detection: its snapshot, what it was, which camera, and when.
struct EventCard: View {
    let event: CameraEvent
    var showCamera = true
    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            ZStack(alignment: .topLeading) {
                HubImage(path: event.thumbUrl ?? event.snapshotUrl) {
                    Theme.card2.overlay(Image(systemName: event.symbol).foregroundStyle(Theme.dim))
                }
                .frame(height: 96).frame(minWidth: 0, maxWidth: .infinity)     // an extra wide picture stays in its tile
                .clipped()
                Label(event.title, systemImage: event.symbol)
                    .font(.caption2.weight(.bold)).labelStyle(.titleAndIcon)
                    .padding(.horizontal, 7).padding(.vertical, 3)
                    .background(.black.opacity(0.55), in: Capsule())
                    .foregroundStyle(.white).padding(6)
                if event.end == nil && Date().timeIntervalSince(event.date) < 180 {
                    Text("NOW").font(.caption2.weight(.heavy)).padding(.horizontal, 6).padding(.vertical, 2)
                        .background(Theme.warn, in: Capsule()).foregroundStyle(.black)
                        .padding(6).frame(maxWidth: .infinity, alignment: .topTrailing)
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            VStack(alignment: .leading, spacing: 1) {
                if let line = event.line { Text(line).font(.caption.weight(.semibold)).lineLimit(2) }
                else if showCamera { Text(event.cameraName ?? event.camera ?? "Camera").font(.caption.weight(.semibold)).lineLimit(1) }
                Text(event.date.formatted(.relative(presentation: .named))).font(.caption2).foregroundStyle(Theme.dim)
            }
            .padding(.horizontal, 2)
        }
        .padding(6)
        .background(Theme.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
    }
}

/// Scroll back through every day Frigate still keeps: each day with how much happened (of the chosen kind).
struct DayStrip: View {
    let days: [CameraDays.Day]
    let kind: String?
    @Binding var selected: CameraDays.Day?

    var body: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                chip(title: "All days", count: nil, active: selected == nil) { selected = nil }
                ForEach(days) { d in
                    let n = kind.map { d.kinds?[$0] ?? 0 } ?? d.count
                    chip(title: label(d), count: n, active: selected?.day == d.day) {
                        selected = selected?.day == d.day ? nil : d
                    }
                    .opacity(n == 0 ? 0.45 : 1)
                }
            }
        }
        .scrollClipDisabled()
    }

    private func label(_ d: CameraDays.Day) -> String {
        guard let date = d.date else { return d.day }
        let cal = Calendar.current
        if cal.isDateInToday(date) { return "Today" }
        if cal.isDateInYesterday(date) { return "Yesterday" }
        return date.formatted(.dateTime.weekday(.abbreviated).month(.abbreviated).day())
    }

    private func chip(title: String, count: Int?, active: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(spacing: 1) {
                Text(title).font(.caption.weight(.semibold)).lineLimit(1)
                if let count { Text("\(count)").font(.caption2.monospacedDigit()).opacity(0.8) }
            }
            .padding(.horizontal, 12).frame(minHeight: 40)
            .foregroundStyle(active ? Theme.onAccent : Theme.fg)
            .background(active ? Theme.accent : Theme.card2, in: Capsule())
        }
        .buttonStyle(.plain)
    }
}

/// Last night on the cameras (10 PM to 6:30 AM) in the hub's words; open it for each visit.
struct OvernightCard: View {
    let note: CameraOvernight
    @Environment(Router.self) private var router
    @State private var open = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Button { withAnimation(.snappy) { open.toggle() } } label: {
                HStack(alignment: .top, spacing: 10) {
                    Image(systemName: "moon.stars.fill").font(.title3).foregroundStyle(Theme.accent)
                    VStack(alignment: .leading, spacing: 3) {
                        Text(note.ready == false ? "So far tonight" : "Last night").font(.caption.weight(.bold))
                            .foregroundStyle(Theme.dim)
                        Text(note.summary ?? "").font(.subheadline).foregroundStyle(Theme.fg)
                            .multilineTextAlignment(.leading)
                    }
                    Spacer(minLength: 0)
                    if !(note.visits ?? []).isEmpty {
                        Image(systemName: open ? "chevron.up" : "chevron.down").font(.caption.weight(.bold))
                            .foregroundStyle(Theme.dim)
                    }
                }
            }
            .buttonStyle(.plain)
            if open {
                ForEach(note.visits ?? []) { v in
                    Button { if let id = v.eventId { router.go(.cameraEvent(id)) } } label: {
                        HStack(spacing: 10) {
                            Text(v.date.formatted(date: .omitted, time: .shortened)).font(.caption.monospacedDigit())
                                .foregroundStyle(Theme.dim).frame(width: 64, alignment: .leading)
                            Text(v.text + ((v.times ?? 1) > 1 ? " (\(v.times ?? 1)×)" : "")).font(.footnote)
                                .foregroundStyle(Theme.fg).multilineTextAlignment(.leading)
                            Spacer(minLength: 0)
                        }
                    }
                    .buttonStyle(.plain).disabled(v.eventId == nil)
                }
            }
        }
        .card()
    }
}

/// Normal cameras two across; wide ones (panoramic, dual-lens) take a full row at their true shape.
struct CameraGrid: View {
    @Environment(Router.self) private var router
    let cameras: [Camera]
    var body: some View {
        if cameras.isEmpty {
            EmptyCard(symbol: "video.slash", title: "No cameras yet", detail: "Cameras come from Frigate once the hub is connected to it.")
        } else {
            VStack(spacing: 10) {
                ForEach(rows, id: \.first!.id) { row in
                    HStack(spacing: 10) {
                        ForEach(row) { c in
                            Button { router.go(.camera(c.id)) } label: {
                                CameraThumb(camera: c)
                                    .aspectRatio(row.count == 1 ? c.aspect : 16 / 10, contentMode: .fit)
                                    .overlay(alignment: .topTrailing) {
                                        if c.online == false {
                                            Text("Offline").font(.caption2.weight(.bold)).padding(.horizontal, 6).padding(.vertical, 2)
                                                .background(.black.opacity(0.6), in: Capsule()).foregroundStyle(.white).padding(8)
                                        }
                                    }
                            }
                            .buttonStyle(.plain)
                        }
                        if row.count == 1 && !row[0].isWide { Color.clear.aspectRatio(16 / 10, contentMode: .fit) }
                    }
                }
            }
        }
    }

    private var rows: [[Camera]] {
        var out: [[Camera]] = []
        var pending: Camera?
        for c in cameras {
            if c.isWide { out.append([c]); continue }
            if let p = pending { out.append([p, c]); pending = nil } else { pending = c }
        }
        if let p = pending { out.append([p]) }
        return out
    }
}

// MARK: - One camera

private struct CameraPlayer: View {
    let url: URL
    let camera: Camera?
    let retry: () -> Void
    @State private var state = PictureState.connecting

    var body: some View {
        ZStack {
            WebPlayer(url: url, onPicture: { state = $0 ? .playing : .failed })
                .opacity(state == .playing ? 1 : 0.01)
            if state != .playing {
                if let camera { CameraThumb(camera: camera) }
                Color.black.opacity(0.45)
                if state == .connecting {
                    ProgressView("Connecting…").tint(.white).foregroundStyle(.white)
                } else {
                    VStack {
                        Text("No live picture").foregroundStyle(.white)
                        Button("Try again", action: retry).buttonStyle(.borderedProminent)
                    }
                }
            }
        }
        .task {
            do { try await Task.sleep(for: .seconds(12)) } catch { return }
            state.timeout()
        }
    }
}

/// Live view through Frigate (a short-lived pass from the hub), at the camera's real shape, then its recent events.
struct CameraView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    let cameraID: String
    @State private var camera: Camera?
    @State private var events: [CameraEvent]?
    @State private var error: String?
    @State private var eventsFailure: String?
    @State private var playerURL: URL?
    @State private var reload = 0
    @State private var fullScreen = false
    var body: some View {
        let cam = camera ?? store.home?.cameras?.first { $0.id == cameraID }
        let aspect = cam?.aspect ?? 16 / 9
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                live(cam, aspect: aspect)
                if let error {
                    LoadFailureNote(message: error) { reload += 1 }
                }
                RecordingsSection(cameraID: cameraID)
                SectionHeader("Recent events")
                if let eventsFailure {
                    LoadFailureNote(message: eventsFailure) { await loadCameraEvents() }
                }
                if let events {
                    if events.isEmpty {
                        EmptyCard(symbol: "video.badge.checkmark", title: "Nothing spotted lately")
                    } else {
                        LazyVGrid(columns: [GridItem(.adaptive(minimum: 160), spacing: 10)], spacing: 10) {
                            ForEach(events) { e in
                                Button { router.go(.cameraEvent(e.id)) } label: { EventCard(event: e, showCamera: false) }
                                    .buttonStyle(.plain)
                            }
                        }
                    }
                } else if eventsFailure == nil { LoadingCard() }
            }
            .padding(.top, 8).screen()
        }
        .background(Backdrop())
        .navigationTitle(cam?.name ?? "Camera")
        .catsStayAway()
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button { retryLive() } label: { Image(systemName: "arrow.clockwise") }.accessibilityLabel("Reload live view")
            }
            if let cam {
                ToolbarItem(placement: .primaryAction) { StarButton(kind: .camera, id: cam.id, name: cam.name) }
            }
        }
        .fullScreenCover(isPresented: $fullScreen) {
            ZStack(alignment: .topTrailing) {
                Color.black.ignoresSafeArea()
                if let playerURL {
                    CameraPlayer(url: playerURL, camera: cam) { fullScreen = false; retryLive() }
                        .aspectRatio(aspect, contentMode: .fit).frame(maxHeight: .infinity)
                }
                Button { fullScreen = false } label: {
                    Image(systemName: "xmark.circle.fill").font(.title).symbolRenderingMode(.hierarchical).foregroundStyle(.white)
                }
                .padding()
            }
        }
        .task(id: reload) { await start(cam) }
        .task { await loadCameraEvents() }
    }

    @ViewBuilder private func live(_ cam: Camera?, aspect: Double) -> some View {
        ZStack(alignment: .bottomTrailing) {
            if let url = playerURL {
                CameraPlayer(url: url, camera: cam) { retryLive() }.id(reload)
            } else {
                if let cam { CameraThumb(camera: cam) } else { Theme.card2 }
                if error == nil { ProgressView("Connecting…").frame(maxWidth: .infinity, maxHeight: .infinity) }
            }
            if playerURL != nil {
                Button { fullScreen = true } label: {
                    Image(systemName: "arrow.up.left.and.arrow.down.right").font(.caption.weight(.bold))
                        .padding(8).background(.black.opacity(0.5), in: Circle()).foregroundStyle(.white)
                }
                .padding(8).accessibilityLabel("Full screen")
            }
        }
        .aspectRatio(aspect, contentMode: .fit)
        .frame(maxWidth: .infinity)
        .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
    }

    private func retryLive() {
        playerURL = nil
        reload += 1
    }

    private func start(_ cam: Camera?) async {
        playerURL = nil
        error = nil
        if camera == nil, let list: CameraList = await hubQuiet("camera list", { try await HubClient.shared.get("/v1/cameras") }) {
            camera = list.cameras.first { $0.id == cameraID }
        }
        guard !Task.isCancelled else { return }
        do {
            let p: CameraPass = try await HubClient.shared.post("/v1/cameras/\(cameraID)/pass", [:], confirm: "Watch \(cam?.name ?? "the camera")")
            let url = await HubClient.shared.resolve(p.playerUrl)
            guard !Task.isCancelled else { return }
            playerURL = url
            if url == nil { error = "Live view isn’t available right now." }
        } catch {
            guard !Task.isCancelled else { return }
            self.error = HubFailure.line(error) ?? "Live view didn’t start."
        }
    }

    private func loadCameraEvents() async {
        let got = await hubLoad { try await HubClient.shared.get("/v1/cameras/events", ["camera": cameraID, "limit": "30"], as: CameraEvents.self) }
        if let e = got.value { events = e.items }
        eventsFailure = got.failure
    }
}

// MARK: - Recordings: scrub back by day and time

/// Every day and hour Frigate keeps video for on this camera. Pick a day, tap an hour, slide to the minute and
/// play two minutes from there (the hub cuts the clip from Frigate's recording).
struct RecordingsSection: View {
    let cameraID: String
    @State private var rec: CameraRecordings?
    @State private var failure: String?
    @State private var day: String?
    @State private var hour: Int?
    @State private var minute: Double = 0
    @State private var playing: PlayAt?

    struct PlayAt: Identifiable { let start: Int; var id: Int { start } }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            SectionHeader("Recordings")
            if let failure {
                LoadFailureNote(message: failure) { await load() }
            } else if let rec {
                if rec.days.isEmpty {
                    EmptyCard(symbol: "film.stack", title: "No recordings kept",
                              detail: "Frigate isn't keeping continuous video for this camera.")
                } else {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(rec.days) { d in
                                ChipButton(title: dayTitle(d.day), active: day == d.day) { day = d.day; hour = nil }
                            }
                        }
                    }
                    .scrollClipDisabled()
                    if let d = rec.days.first(where: { $0.day == day }) {
                        hourBar(d)
                        if let hour, let start = startOf(d.day, hour: hour) {
                            VStack(alignment: .leading, spacing: 6) {
                                Text(start.addingTimeInterval(minute * 60).formatted(date: .omitted, time: .shortened))
                                    .font(.headline.monospacedDigit())
                                Slider(value: $minute, in: 0...58, step: 1)
                                Button {
                                    playing = PlayAt(start: Int(start.timeIntervalSince1970) + Int(minute) * 60)
                                } label: {
                                    Label("Play 2 minutes from here", systemImage: "play.fill").frame(maxWidth: .infinity)
                                }
                                .buttonStyle(.borderedProminent).tint(Theme.accent)
                            }
                            .card(padding: 12)
                        }
                    }
                }
            } else { LoadingCard() }
        }
        .task { await load() }
        .sheet(item: $playing) { p in
            ClipPlayer(path: "/v1/cameras/\(cameraID)/recording.mp4?start=\(p.start)&seconds=120")
                .presentationDetents([.medium, .large])
        }
    }

    private func hourBar(_ d: CameraRecordings.Day) -> some View {
        let byHour = Dictionary(uniqueKeysWithValues: d.hours.map { ($0.hour, $0) })
        return VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 2) {
                ForEach(0..<24, id: \.self) { h in
                    let got = byHour[h]
                    Button { if got != nil { hour = h; minute = 0 } } label: {
                        RoundedRectangle(cornerRadius: 3)
                            .fill(fill(got, h))
                            .overlay(alignment: .top) {
                                if (got?.events ?? 0) > 0 { Circle().fill(Theme.warn).frame(width: 4, height: 4).padding(.top, 3) }
                            }
                            .frame(height: 34)
                    }
                    .buttonStyle(.plain).disabled(got == nil)
                    .accessibilityLabel("\(h):00\(got == nil ? ", nothing kept" : "")")
                }
            }
            HStack { Text("12 AM"); Spacer(); Text("6"); Spacer(); Text("Noon"); Spacer(); Text("6"); Spacer(); Text("11 PM") }
                .font(.caption2).foregroundStyle(Theme.dim)
        }
    }

    private func fill(_ got: CameraRecordings.Hour?, _ h: Int) -> Color {
        guard let got else { return Theme.card2 }
        if hour == h { return Theme.accent }
        return Theme.accent.opacity(0.35 + 0.65 * Double(got.minutes) / 60)
    }

    private func startOf(_ day: String, hour: Int) -> Date? {
        let f = DateFormatter(); f.calendar = Calendar(identifier: .gregorian); f.dateFormat = "yyyy-MM-dd"; f.timeZone = .current
        return f.date(from: day).flatMap { Calendar.current.date(byAdding: .hour, value: hour, to: $0) }
    }

    private func dayTitle(_ day: String) -> String {
        let f = DateFormatter(); f.calendar = Calendar(identifier: .gregorian); f.dateFormat = "yyyy-MM-dd"; f.timeZone = .current
        guard let d = f.date(from: day) else { return day }
        if Calendar.current.isDateInToday(d) { return "Today" }
        if Calendar.current.isDateInYesterday(d) { return "Yesterday" }
        return d.formatted(.dateTime.weekday(.abbreviated).month(.abbreviated).day())
    }

    private func load() async {
        let got = await hubLoad { try await HubClient.shared.get("/v1/cameras/\(cameraID)/recordings", as: CameraRecordings.self) }
        rec = got.value
        failure = got.value == nil ? (got.failure ?? "Couldn't read the recordings.") : nil
        if day == nil { day = rec?.days.first?.day }
    }
}

// MARK: - One event

/// The snapshot, what Frigate saw, and the clip.
struct CameraEventView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    let eventID: String
    @State private var event: CameraEvent?
    @State private var failed = false
    @State private var playClip = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if let e = event {
                    ZStack {
                        if playClip, let clip = e.clipUrl {
                            ClipPlayer(path: clip)
                        } else {
                            HubImage(path: e.snapshotUrl ?? e.thumbUrl, contentMode: .fit) { Theme.card2 }
                            if e.clipUrl != nil {
                                Button { playClip = true } label: {
                                    Image(systemName: "play.circle.fill").font(.system(size: 54)).symbolRenderingMode(.hierarchical)
                                        .foregroundStyle(.white)
                                }
                                .accessibilityLabel("Play clip")
                            }
                        }
                    }
                    .frame(maxWidth: .infinity, minHeight: 200)
                    .background(.black)
                    .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
                    RowsCard {
                        detail("What", e.title + (e.score.map { " · \(Int($0 * 100))% sure" } ?? ""), symbol: e.symbol)
                        detail("Camera", e.cameraName ?? e.camera ?? "Camera", symbol: "video.fill")
                        detail("When", e.date.formatted(date: .abbreviated, time: .shortened), symbol: "clock")
                        if let end = e.end.flatMap(ISO.parse) {
                            detail("Lasted", Duration.seconds(max(1, end.timeIntervalSince(e.date))).formatted(.units(allowed: [.minutes, .seconds], width: .abbreviated)), symbol: "timer")
                        }
                        if let z = e.zones, !z.isEmpty { detail("Zones", z.joined(separator: ", ").capitalized, symbol: "square.dashed") }
                    }
                    if let cam = e.camera {
                        Button { router.go(.camera(cam)) } label: {
                            Label("Watch \(e.cameraName ?? "this camera") live", systemImage: "dot.radiowaves.left.and.right")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.borderedProminent).tint(Theme.accent).controlSize(.large)
                    }
                    WrongDetectionButton(eventID: e.id, label: e.label)
                } else if failed {
                    EmptyCard(symbol: "video.slash", title: "That event is gone", detail: "Frigate may have cleaned it up already.")
                } else { LoadingCard() }
            }
            .padding(.top, 8).screen()
        }
        .background(Backdrop())
        .navigationTitle(event?.title ?? "Event")
        .catsStayAway()
        .navigationBarTitleDisplayMode(.inline)
        .task {
            if let e = store.recentEvents?.first(where: { $0.id == eventID }) { event = e; return }
            if let e: CameraEvent = await hubQuiet("camera event", { try await HubClient.shared.get("/v1/cameras/events/\(eventID)") }) { event = e } else { failed = true }
        }
    }

    private func detail(_ k: String, _ v: String, symbol: String) -> some View {
        HStack(spacing: 12) {
            Image(systemName: symbol).foregroundStyle(Theme.accent).frame(width: 22)
            Text(k).foregroundStyle(Theme.dim)
            Spacer()
            Text(v).multilineTextAlignment(.trailing)
        }
        .font(.subheadline).padding(.vertical, 6)
    }
}


/// "Not a person": Frigate+ learns from it and the hub stops alerting for that spot.
struct WrongDetectionButton: View {
    @Environment(HomeStore.self) private var store
    let eventID: String
    let label: String
    @State private var done = false
    @State private var busy = false

    static func title(_ label: String) -> String {
        switch label {
        case "person": "Not a person"
        case "car", "truck", "motorcycle", "bus": "Not a car"
        case "package": "Not a package"
        case "dog", "cat", "deer", "bear", "horse", "fox", "raccoon": "Not an animal"
        default: "Wrong detection"
        }
    }

    var body: some View {
        Button {
            busy = true
            Task {
                defer { busy = false }
                do {
                    try await HubClient.shared.send("/v1/cameras/events/\(eventID)/wrong")
                    done = true
                    store.show("Got it", "Frigate learns from this, and you won't get alerts for that spot.")
                } catch { store.show(error.localizedDescription, isError: true) }
            }
        } label: {
            Label(done ? "Marked as wrong" : Self.title(label), systemImage: done ? "checkmark" : "hand.thumbsdown")
                .frame(maxWidth: .infinity)
        }
        .buttonStyle(.bordered).controlSize(.large)
        .disabled(done || busy)
    }
}
