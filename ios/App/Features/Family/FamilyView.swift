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
                    if router.allows(.chores) {
                        SectionTile(symbol: "star.fill", title: "Chores", detail: choreDetail) { router.go(.chores) }
                    }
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
                    if router.allows(.shopping) {
                        SectionTile(symbol: "cart.fill", title: "Shopping", detail: "Shopping lists") { router.go(.shopping) }
                    }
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
        .task {
            guard router.allows(.chores) else { return }
            let result = await hubQuiet("chores/all") { try await HubClient.shared.fetch("/v1/chores/all", as: Boards.self) }
            chores = result?.savedAt == nil ? result?.value.boards : nil
        }
        .task { if store.me?.can(.tripsView) == true { await TripStore.shared.load() } }
    }

    private let grid = [GridItem(.adaptive(minimum: 150), spacing: 10)]
    private var choreDetail: String {
        guard let chores else { return "View boards" }
        let total = chores.reduce(0) { $0 + $1.items.count }
        guard total > 0 else { return chores.isEmpty ? "No boards linked" : "No chores today" }
        return "\(chores.reduce(0) { $0 + $1.doneCount })/\(total) done today"
    }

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

    @State private var loadID = UUID()
    @State private var adding = false
    @State private var updating: Set<String> = []
    private var canAdd: Bool { store.me?.can(.shoppingAdd) == true }
    private var selected: ShoppingLists.ShoppingList? {
        guard let listID else { return data?.lists.first }
        return data?.lists.first { $0.id == listID }
    }
    private var pending: [Outbox.Item] {
        guard let selected, store.previewing == nil else { return [] }
        return Outbox.shared.shoppingItems(in: selected.id)
    }

    var body: some View {
        List {
            if let data {
                if data.lists.count > 1 {
                    Picker("List", selection: Binding(get: { selected?.id ?? "" }, set: { listID = $0 })) {
                        ForEach(data.lists) { Text($0.name).tag($0.id) }
                    }
                    .disabled(adding)
                }
                if let list = selected {
                    Section(list.name) {
                        if canAdd {
                            HStack {
                                TextField("Add an item", text: $newItem).onSubmit(add)
                                Button(adding ? "Adding…" : "Add", action: add)
                                    .disabled(newItem.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                            }
                            .disabled(adding)
                        }
                        ForEach(pending) { item in
                            Label(item.label ?? "Item", systemImage: "clock")
                                .accessibilityHint("Waiting to send")
                        }
                        if !pending.isEmpty {
                            Text("Waiting to send when home reconnects.").font(.caption)
                        } else if list.items.isEmpty {
                            Text("No items on this list.").foregroundStyle(Theme.dim)
                        }
                        ForEach(list.items) { item in
                            Button { toggle(item, in: list) } label: {
                                HStack {
                                    Image(systemName: item.done ? "checkmark.circle.fill" : "circle")
                                        .foregroundStyle(item.done ? Theme.accent : Theme.dim)
                                    Text(item.text).strikethrough(item.done).foregroundStyle(item.done ? Theme.dim : Theme.fg)
                                }
                            }
                            .accessibilityLabel(item.text)
                            .accessibilityValue(item.done ? "Checked" : "Unchecked")
                            .disabled(updating.contains(item.id) || (!canAdd && store.me?.can(.familyEdit) != true))
                        }
                    }
                } else {
                    Text("No shopping lists yet. Create a list in Mealie, then pull down to refresh.")
                }
            } else if loadFailure == nil { ProgressView("Loading shopping lists…") }
        }
        .scrollContentBackground(.hidden).background(Backdrop())
        .navigationTitle("Shopping")
        .sheet(isPresented: $fromPhoto) { PhotoReadSheet(hint: .shopping) { Task { await load() } } }
        .toolbar {
            if canAdd {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { fromPhoto = true } label: { Label("From a photo", systemImage: "doc.viewfinder") }
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button { router.go(.shopBuilder([])) } label: { Label("Build from meals", systemImage: "wand.and.stars") }
                }
            }
        }
        .loadFailure(loadFailure) { await load() }
        .task { await load() }
        .refreshable { await load() }
        .onChange(of: pending.map(\.id)) { old, new in
            if old.contains(where: { !new.contains($0) }) { Task { await load() } }
        }
    }

    private func load() async {
        let id = UUID()
        loadID = id
        let got = await hubLoad { try await HubClient.shared.fetch("/v1/shopping", as: ShoppingLists.self) }
        guard loadID == id else { return }
        if let result = got.value {
            data = result.value
            if selected == nil { listID = nil }
            loadFailure = result.savedAt == nil ? nil : "Showing a saved list. Recent changes may be missing."
        } else if let failure = got.failure { loadFailure = failure }
    }

    private func add() {
        let text = newItem.trimmingCharacters(in: .whitespacesAndNewlines)
        guard canAdd, !adding, !text.isEmpty, let id = selected?.id else { return }
        adding = true
        Task {
            defer { adding = false }
            do {
                let reply = try await Outbox.shared.sendOrQueue("/v1/shopping/\(id)/items", ["text": text], label: "\(text) (shopping)")
                if let reply {
                    if try HubClient.decoder.decode(ActionReply.self, from: reply).dryRun == true {
                        store.show("Practice mode", "The list wasn’t changed.")
                        return
                    }
                    newItem = ""
                    await load()
                } else {
                    newItem = ""
                    store.show("Waiting to send", "It will send when home is back.")
                }
            } catch { store.failed("Couldn’t add the item", error) }
        }
    }

    private func toggle(_ item: ShoppingLists.Item, in list: ShoppingLists.ShoppingList) {
        guard updating.insert(item.id).inserted else { return }
        Task {
            defer { updating.remove(item.id) }
            guard let reply = await hubAct("Couldn't update the list", {
                try await HubClient.shared.call("PATCH", "/v1/shopping/\(list.id)/items/\(item.id)", body: ["done": !item.done], as: ActionReply.self)
            }) else { return }
            if reply.dryRun == true { store.show("Practice mode", "The list wasn’t changed."); return }
            await load()
        }
    }
}

/// Adults: everyone's chores and pending reward approvals.
struct ChoresManageView: View {
    @Environment(HomeStore.self) private var store
    @State private var loadFailure: String?
    @State private var boards: [ChoreBoard]?
    private struct Reply: Decodable { var boards: [ChoreBoard] }

    var body: some View {
        List {
            if let boards {
                if boards.isEmpty { Text("No chore boards linked. Ask a grown-up to check the family board setup.") }
                ForEach(boards, id: \.personId) { b in
                    Section {
                        if b.items.isEmpty { Text("No chores on this board.") }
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
            } else if loadFailure == nil { ProgressView("Loading chores…") }
        }
        .scrollContentBackground(.hidden).background(Backdrop())
        .navigationTitle("Chores")
        .loadFailure(loadFailure) { await load() }
        .task { await load() }
        .refreshable { await load() }
    }

    private func load() async {
        let got = await hubLoad { try await HubClient.shared.fetch("/v1/chores/all", as: Reply.self) }
        if let result = got.value {
            boards = result.value.boards
            loadFailure = result.savedAt == nil ? nil : "Showing saved chores. Today’s progress may have changed."
        } else if let failure = got.failure { loadFailure = failure }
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
