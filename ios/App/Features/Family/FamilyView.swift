import SwiftUI

struct FamilyView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    @State private var chores: [ChoreBoard]?
    @State private var fromPhoto = false
    private struct Boards: Decodable { var boards: [ChoreBoard] }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if NowLayout.on { NowAskBar().padding(.top, 6) }
                TodaySection().padding(.top, 6)
                if isParent { ApprovalsSection() }
                LazyVGrid(columns: grid, spacing: 10) {
                    SectionTile(symbol: "calendar", title: "Calendar", detail: "This week") { router.go(.calendar) }
                    SectionTile(symbol: "star.fill", title: "Chores", detail: chores.map { b in "\(b.reduce(0) { $0 + $1.doneCount })/\(b.reduce(0) { $0 + $1.items.count }) done today" } ?? "Points and rewards") { router.go(.chores) }
                    if store.me?.can(.tripsView) == true {
                        SectionTile(symbol: "suitcase.rolling.fill", title: "Trips", detail: tripDetail) { router.go(.trips) }
                    }
                    if canReadPhotos {
                        SectionTile(symbol: "doc.viewfinder", title: "From a photo", detail: "Flyer, list or note") { fromPhoto = true }
                    }
                    if store.home?.shows("inventory") ?? true {
                        SectionTile(symbol: "shippingbox.fill", title: "Inventory", detail: store.home?.feature("inventory")?.detail ?? "Where is it?",
                                    alert: store.home?.feature("inventory")?.isSetup == true) { router.go(.inventory) }
                    }
                }
                .padding(.top, 8)

                // Everything about food in one place: tonight, the ovens, recipes and the list.
                SectionHeader("Kitchen")
                LazyVGrid(columns: grid, spacing: 10) {
                    SectionTile(symbol: "fork.knife", title: "Dinners", detail: store.home?.today?.dinner?.title ?? "Plan the week") { router.go(.meals) }
                    if store.me?.can(.appliances) == true {
                        SectionTile(symbol: "oven.fill", title: "Ovens", detail: ovenLine) { router.go(.kitchen(nil)) }
                    }
                    if store.home?.shows("recipes") ?? true {
                        SectionTile(symbol: "book.fill", title: "Recipes", detail: store.home?.feature("recipes")?.detail ?? recipesLine) { router.go(.recipes) }
                    }
                    SectionTile(symbol: "cart.fill", title: "Shopping", detail: "Lists") { router.go(.shopping) }
                    SectionTile(symbol: "leaf.fill", title: "Holidays", detail: "Feasts, menus, prep") { router.go(.feasts) }
                    SectionTile(symbol: "list.bullet.clipboard", title: "Shop for meals", detail: "A feast or the weeks ahead") { router.go(.shopBuilder([])) }
                }

                if isParent {
                    SectionHeader("Together")
                    LazyVGrid(columns: grid, spacing: 10) {
                        if store.me?.can(.familyEdit) == true {
                            SectionTile(symbol: "megaphone.fill", title: "Intercom", detail: "Announce on the speakers") { router.go(.intercom) }
                        }
                        SectionTile(symbol: "key.horizontal.fill", title: "Leaving", detail: "Last one out check") { router.go(.leaving) }
                        if store.me?.can(.guests) == true {
                            SectionTile(symbol: "ticket.fill", title: "Guest passes", detail: "Wi-Fi and door code") { router.go(.guestPasses) }
                        }
                        if store.me?.can(.choresManage) == true {
                            SectionTile(symbol: "moon.stars.fill", title: "Bedtimes", detail: "Kids' night screen") { router.go(.bedtimes) }
                            SectionTile(symbol: "film.stack", title: "Kids' ratings", detail: "What each child may watch") { router.go(.kidRatings) }
                        }
                    }
                }

                if store.me?.can(.networkManage) == true || isParent {
                    ParentsSection()
                }
            }
            .screen()
        }
        .background(Backdrop())
        .navigationTitle("Family")
        .topBar()
        .sheet(isPresented: $fromPhoto) { PhotoReadSheet(hint: .auto) }
        .task { chores = (await hubQuiet("chores/all", { try await HubClient.shared.get("/v1/chores/all", as: Boards.self) }))?.boards }
        .task { if store.me?.can(.tripsView) == true { await TripStore.shared.load() } }
    }

    private let grid = [GridItem(.adaptive(minimum: 150), spacing: 10)]
    private var isParent: Bool { store.role == .admin || store.role == .adult }
    /// A child can photograph a list for the shopping list; grown-ups get the calendar and chores too.
    private var canReadPhotos: Bool { store.me?.can(.familyEdit) == true || store.me?.can(.choresManage) == true || store.me?.can(.shoppingAdd) == true }

    private var ovenLine: String {
        let ovens = (store.home?.devices ?? []).filter { $0.kind == .oven }
        if let on = ovens.first(where: { $0.isOn }) { return DeviceSymbols.value(on) }
        return "Preheat and timers"
    }
    private var recipesLine: String {
        let n = SettingsStore.shared.favorites(.recipe).count
        if n > 0 { return "\(n) starred" }
        if let all = store.home?.feature("recipes")?.count, all > 0 { return "\(all) recipes" }
        return "Add, edit, find"
    }

    private var tripDetail: String {
        guard let t = TripStore.shared.list?.next else { return "Plan in TREK" }
        return t.isOn ? "On the trip now" : "\(t.title) · \(t.countdown)"
    }
}

struct CalendarView: View {
    @ScaledMetric(relativeTo: .subheadline) private var timeWidth: CGFloat = 72
    @State private var events: [CalendarEvent]?
    private struct Reply: Decodable { var events: [CalendarEvent] }

    var body: some View {
        List {
            if let events {
                let days = Dictionary(grouping: events) { e in ISO.parse(e.start).map { Calendar.current.startOfDay(for: $0) } ?? .distantPast }
                ForEach(days.keys.sorted(), id: \.self) { day in
                    Section(day.formatted(.dateTime.weekday(.wide).month().day())) {
                        ForEach((days[day] ?? []).sorted { ($0.isAllDay ? 0 : 1, ISO.parse($0.start) ?? .distantFuture) < ($1.isAllDay ? 0 : 1, ISO.parse($1.start) ?? .distantFuture) }, id: \.stableID) { e in
                            HStack(alignment: .top, spacing: 12) {
                                Text(e.isAllDay ? "All day" : clock(e.start)).font(.subheadline.monospacedDigit()).foregroundStyle(Theme.dim).lineLimit(1).minimumScaleFactor(0.7).frame(width: timeWidth, alignment: .leading)
                                VStack(alignment: .leading) {
                                    Text(e.title).font(.subheadline.weight(.medium))
                                    if let w = e.who { Text(w).font(.caption).foregroundStyle(Theme.dim) }
                                }
                            }
                        }
                    }
                }
                if events.isEmpty { ContentUnavailableView("A quiet week", systemImage: "calendar") }
            } else { ProgressView() }
        }
        .scrollContentBackground(.hidden).background(Backdrop())
        .navigationTitle("Calendar")
        .task {
            let r: Reply? = await hubQuiet("calendar", { try await HubClient.shared.get("/v1/calendar", ["days": "7"]) })
            events = r?.events ?? []
        }
    }
}

struct ShoppingView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    @State private var loadFailure: String?
    @State private var data: ShoppingLists?
    @State private var newItem = ""
    @State private var listID: String?
    @State private var fromPhoto = false

    var body: some View {
        List {
            if let data {
                if data.lists.count > 1 {
                    Picker("List", selection: Binding(get: { listID ?? data.lists.first?.id ?? "" }, set: { listID = $0 })) {
                        ForEach(data.lists) { Text($0.name).tag($0.id) }
                    }
                    .pickerStyle(.segmented)
                }
                let list = data.lists.first { $0.id == (listID ?? data.lists.first?.id) }
                Section {
                    HStack {
                        TextField("Add an item", text: $newItem).onSubmit(add)
                        Button("Add", action: add).disabled(newItem.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                    ForEach(list?.items ?? []) { item in
                        Button { toggle(item, in: list) } label: {
                            HStack {
                                Image(systemName: item.done ? "checkmark.circle.fill" : "circle").foregroundStyle(item.done ? Theme.accent : Theme.dim)
                                Text(item.text).strikethrough(item.done).foregroundStyle(item.done ? Theme.dim : Theme.fg)
                            }
                        }
                        .disabled(store.me?.can(.familyEdit) != true)
                    }
                }
            } else { ProgressView() }
        }
        .scrollContentBackground(.hidden).background(Backdrop())
        .navigationTitle("Shopping")
        .sheet(isPresented: $fromPhoto) { PhotoReadSheet(hint: .shopping) { Task { await load() } } }
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button { fromPhoto = true } label: { Label("From a photo", systemImage: "doc.viewfinder") }
            }
            ToolbarItem(placement: .topBarTrailing) {
                Button { router.go(.shopBuilder([])) } label: { Label("Build from meals", systemImage: "wand.and.stars") }
            }
        }
        .loadFailure(loadFailure) { await load() }
        .task { await load() }
        .refreshable { await load() }
    }

    private func load() async {
        let got = await hubLoad { try await HubClient.shared.get("/v1/shopping", as: ShoppingLists.self) }
        if let v = got.value { data = v }
        loadFailure = got.failure
    }

    private func add() {
        let t = newItem.trimmingCharacters(in: .whitespaces)
        guard !t.isEmpty, let id = listID ?? data?.lists.first?.id else { return }
        newItem = ""
        Task {
            do {
                if try await Outbox.shared.send("/v1/shopping/\(id)/items", ["text": t], label: "\(t) (shopping)") { await load() }
                else {
                    // Offline: show it on the list straight away; it's sent when home is back.
                    if let i = data?.lists.firstIndex(where: { $0.id == id }) {
                        data?.lists[i].items.append(.init(id: "pending-\(UUID().uuidString)", text: t, done: false))
                    }
                    store.show("Added", "It's sent when home is back")
                }
            } catch { store.show(error.localizedDescription, isError: true) }
        }
    }

    private func toggle(_ item: ShoppingLists.Item, in list: ShoppingLists.ShoppingList?) {
        guard let list else { return }
        Task {
            _ = await hubAct("Couldn't update the list", { try await HubClient.shared.call("PATCH", "/v1/shopping/\(list.id)/items/\(item.id)", body: ["done": !item.done], as: Empty.self) })
            await load()
        }
    }
}

/// Adults: everyone's chores and pending reward approvals.
struct ChoresManageView: View {
    @Environment(HomeStore.self) private var store
    @State private var boards: [ChoreBoard]?
    private struct Reply: Decodable { var boards: [ChoreBoard] }

    var body: some View {
        List {
            if let boards {
                ForEach(boards, id: \.person) { b in
                    Section {
                        ForEach(b.items) { c in
                            HStack {
                                Image(systemName: c.waiting ? "hourglass.circle.fill" : c.done ? "checkmark.circle.fill" : "circle")
                                    .foregroundStyle(c.waiting ? Theme.warn : c.done ? Theme.accent : Theme.dim)
                                Text("\(c.icon ?? "") \(c.title)")
                                Spacer()
                                if c.waiting { Text("Check").font(.caption.weight(.semibold)).foregroundStyle(Theme.warn) }
                                if let p = c.points { Text("+\(p)").font(.caption.weight(.semibold)).foregroundStyle(Theme.star) }
                            }
                        }
                    } header: {
                        HStack { Text(b.person ?? ""); Spacer(); Label("\(b.points)", systemImage: "star.fill").foregroundStyle(Theme.star) }
                    }
                }
                Section {
                    Button { router.showInbox = true } label: { Label("Reward requests are in your inbox", systemImage: "bell") }
                }
            } else { ProgressView() }
        }
        .scrollContentBackground(.hidden).background(Backdrop())
        .navigationTitle("Chores")
        .task { boards = (await hubQuiet("chores/all", { try await HubClient.shared.get("/v1/chores/all", as: Reply.self) }))?.boards ?? [] }
    }

    @Environment(Router.self) private var router
}

struct InventoryView: View {
    @State private var query = ""
    @State private var items: [InventoryItem] = []
    /// The last search did not come back (the hub has no inventory set up, or it could not be reached).
    @State private var failed = false
    var body: some View {
        List {
            // Search-only: with nothing typed the page said nothing at all.
            if query.isEmpty {
                ContentUnavailableView("Find anything in the house", systemImage: "shippingbox",
                                       description: Text("Type what you're looking for, like a drill or the passports, and where it is shows here."))
            } else if failed {
                ContentUnavailableView("The inventory didn't answer", systemImage: "exclamationmark.magnifyingglass",
                                       description: Text("The hub couldn't search it just now. If nothing is set up there yet, things added to the house inventory show here."))
            }
            ForEach(items) { i in
                VStack(alignment: .leading, spacing: 3) {
                    Text(i.name).font(.body.weight(.medium))
                    if let l = i.location { Label(l, systemImage: "mappin.and.ellipse").font(.caption).foregroundStyle(Theme.accent) }
                    if let d = i.detail { Text(d).font(.caption).foregroundStyle(Theme.dim) }
                    if let s = i.lastService { Text("Last serviced \(s)").font(.caption2).foregroundStyle(Theme.dim) }
                }
            }
            if items.isEmpty && !query.isEmpty && !failed { ContentUnavailableView.search(text: query) }
        }
        .scrollContentBackground(.hidden).background(Backdrop())
        .navigationTitle("Inventory")
        .searchable(text: $query, prompt: "Where is the…")
        .task(id: query) {
            guard !query.isEmpty else { items = []; failed = false; return }
            try? await Task.sleep(for: .milliseconds(300))
            guard !Task.isCancelled else { return }
            if let l: InventoryList = await hubQuiet("inventory/search", { try await HubClient.shared.get("/v1/inventory/search", ["q": query]) }) {
                items = l.items; failed = false
            } else {
                items = []; failed = true
            }
        }
    }
}
