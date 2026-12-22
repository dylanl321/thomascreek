import SwiftUI
import PhotosUI

// MARK: - From a photo: a flyer, a list or a note becomes events, chores and shopping to check before saving
//
// The hub reads the picture (POST /v1/family/read) and answers a draft; nothing is saved until the person taps
// Save, and then each kept line goes through the usual routes (/v1/family/items, /v1/shopping/...), which check
// who may change the board and the list. Only the photo the person took or picked is sent, once.

struct FamilyDraft: Codable {
    struct Event: Codable, Identifiable {
        var title: String
        var date: String
        var endDate: String?
        var time: String?
        var kind: String?
        var people: [String]?
        var notes: String?
        var keep: Bool? = true
        /// Stable while the person edits the title (the list keeps focus in the right row).
        var id = UUID()
        enum CodingKeys: String, CodingKey { case title, date, endDate, time, kind, people, notes, keep }
    }
    struct Chore: Codable, Identifiable {
        var title: String
        var repeat_: String?
        var weekdays: [String]?
        var points: Int?
        var people: [String]?
        var notes: String?
        var keep: Bool? = true
        var id = UUID()
        enum CodingKeys: String, CodingKey { case title, repeat_ = "repeat", weekdays, points, people, notes, keep }
    }
    struct May: Codable { var events: Bool?; var chores: Bool?; var shopping: Bool?; var recipe: Bool? }

    var by: String?
    var kind: String?
    var summary: String?
    var note: String?
    var events: [Event] = []
    var chores: [Chore] = []
    var shopping: [String] = []
    var recipe: RecipeDraft?
    var unsureWords: [String]?
    var may: May?
    var family: [String]?
}

enum PhotoHint: String { case auto, board, shopping, recipe }

enum PhotoReader {
    /// Smaller is quicker and cheaper; 1600 px still reads small print on a flyer.
    static func jpeg(_ image: UIImage, longSide: CGFloat = 1600) -> Data? {
        let s = image.size
        let scale = min(1, longSide / max(s.width, s.height, 1))
        let size = CGSize(width: floor(s.width * scale), height: floor(s.height * scale))
        let fmt = UIGraphicsImageRendererFormat.default(); fmt.scale = 1
        let small = UIGraphicsImageRenderer(size: size, format: fmt).image { _ in image.draw(in: CGRect(origin: .zero, size: size)) }
        return small.jpegData(compressionQuality: 0.7)
    }

    /// The phone reads the text too (free, on the device); the hub uses it as a hint, and as the whole reading
    /// when it can't ask the model.
    static func read(_ image: UIImage, hint: PhotoHint) async throws -> FamilyDraft {
        let text = await TextReader.read(image)
        var body: [String: Any] = ["hint": hint.rawValue, "text": String(text.prefix(12_000))]
        if let data = jpeg(image) { body["image"] = data.base64EncodedString(); body["media_type"] = "image/jpeg" }
        let raw = try await HubClient.shared.raw("POST", "/v1/family/read", body: try JSONSerialization.data(withJSONObject: body), timeout: 50)
        return try HubClient.decoder.decode(FamilyDraft.self, from: raw)
    }
}

/// Pick or take a photo, then check what was read.
struct PhotoReadSheet: View {
    @Environment(HomeStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    var hint: PhotoHint = .auto
    var onSaved: () -> Void = {}
    @State private var picked: PhotosPickerItem?
    @State private var camera = false
    @State private var busy = false
    @State private var draft: FamilyDraft?

    var body: some View {
        NavigationStack {
            Group {
                if let draft {
                    DraftReview(draft: draft) { dismiss(); onSaved() }
                } else {
                    List {
                        Section {
                            if UIImagePickerController.isSourceTypeAvailable(.camera) {
                                Button { camera = true } label: { Label("Take a photo", systemImage: "camera") }
                            }
                            PhotosPicker(selection: $picked, matching: .images) { Label("Choose a photo", systemImage: "photo") }
                        } footer: { Text(footer) }
                        if busy {
                            Section { HStack(spacing: 10) { ProgressView(); Text("Reading the photo…").foregroundStyle(Theme.dim) } }
                        }
                    }
                }
            }
            .navigationTitle(draft == nil ? title : "Check what was read")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } } }
            .onChange(of: picked) { _, item in
                guard let item else { return }
                Task { if let d = try? await item.loadTransferable(type: Data.self), let img = UIImage(data: d) { await read(img) } }
            }
            .fullScreenCover(isPresented: $camera) {
                CameraPicker { img in camera = false; if let img { Task { await read(img) } } }.ignoresSafeArea()
            }
        }
    }

    private var title: String {
        switch hint {
        case .shopping: "List from a photo"
        case .recipe: "Recipe from a photo"
        default: "From a photo"
        }
    }

    private var footer: String {
        switch hint {
        case .shopping: "A handwritten list, a note on the fridge or a receipt. You check every item before it goes on the list."
        default: "A school flyer, an invitation, a game schedule or a handwritten list. Dates go to the calendar, jobs to chores, things to buy to the shopping list. You check everything before it's saved."
        }
    }

    private func read(_ img: UIImage) async {
        busy = true
        defer { busy = false }
        do {
            let d = try await PhotoReader.read(img, hint: hint)
            if d.events.isEmpty, d.chores.isEmpty, d.shopping.isEmpty, d.recipe == nil {
                store.show("Nothing to add in that photo", d.summary)
            } else { draft = d }
        } catch { store.show(error.localizedDescription, isError: true) }
    }
}

/// Every line with a tick: untick what's wrong, fix the words, dates and people, then Save.
struct DraftReview: View {
    @Environment(HomeStore.self) private var store
    @State var draft: FamilyDraft
    let onSaved: () -> Void
    @State private var lists: ShoppingLists?
    @State private var listID: String?
    @State private var shopKeep: [Bool] = []
    @State private var editingRecipe = false
    @State private var saving = false

    var body: some View {
        Form {
            Section {
                if let s = draft.summary, !s.isEmpty { Text(s).font(.subheadline.weight(.medium)) }
                if let n = draft.note { Label(n, systemImage: "info.circle").font(.caption).foregroundStyle(Theme.dim) }
                if let u = draft.unsureWords, !u.isEmpty {
                    Label("Hard to read: \(u.joined(separator: ", ")). Check those lines.", systemImage: "eye")
                        .font(.caption).foregroundStyle(.orange)
                }
            }
            if !draft.events.isEmpty {
                Section { ForEach($draft.events) { $e in eventRow($e) } } header: { Text("Calendar") }
            }
            if !draft.chores.isEmpty {
                Section { ForEach($draft.chores) { $c in choreRow($c) } } header: { Text("Chores") }
            }
            if !draft.shopping.isEmpty {
                Section {
                    if let l = lists?.lists, l.count > 1 {
                        Picker("List", selection: Binding(get: { listID ?? l.first?.id ?? "" }, set: { listID = $0 })) {
                            ForEach(l) { Text($0.name).tag($0.id) }
                        }
                    }
                    ForEach(draft.shopping.indices, id: \.self) { i in
                        HStack {
                            tick(Binding(get: { shopKeep.indices.contains(i) ? shopKeep[i] : true },
                                         set: { if shopKeep.indices.contains(i) { shopKeep[i] = $0 } }))
                            TextField("Item", text: Binding(get: { draft.shopping.indices.contains(i) ? draft.shopping[i] : "" },
                                                            set: { if draft.shopping.indices.contains(i) { draft.shopping[i] = $0 } }))
                        }
                    }
                } header: { Text("Shopping") }
            }
            if let r = draft.recipe {
                Section {
                    Button { editingRecipe = true } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            Label("Check and save “\(r.title)”", systemImage: "book.fill")
                            Text("\(r.ingredients.count) ingredients, \(r.steps.count) steps").font(.caption).foregroundStyle(Theme.dim)
                        }
                    }
                } header: { Text("Recipe") }
            }
            if keptCount > 0 {
                Section {
                    Button { save() } label: {
                        HStack { Spacer(); if saving { ProgressView() } else { Text("Save \(keptCount) \(keptCount == 1 ? "line" : "lines")").bold() }; Spacer() }
                    }
                    .disabled(saving)
                } footer: { Text("Only ticked lines are saved.") }
            }
        }
        .task {
            shopKeep = Array(repeating: true, count: draft.shopping.count)
            if !draft.shopping.isEmpty { lists = await hubQuiet("shopping", { try await HubClient.shared.get("/v1/shopping", as: ShoppingLists.self) }) }
        }
        .sheet(isPresented: $editingRecipe) {
            if let r = draft.recipe {
                RecipeEditor(slug: nil, draft: r) { slug in
                    editingRecipe = false
                    if slug != nil { draft.recipe = nil; if keptCount == 0 { onSaved() } }
                }
            }
        }
    }

    private var people: [String] { draft.family ?? [] }

    private var keptCount: Int {
        draft.events.filter { $0.keep != false }.count + draft.chores.filter { $0.keep != false }.count
            + shopKeep.prefix(draft.shopping.count).filter { $0 }.count
    }

    private func tick(_ on: Binding<Bool>) -> some View {
        Button { on.wrappedValue.toggle() } label: {
            Image(systemName: on.wrappedValue ? "checkmark.circle.fill" : "circle").foregroundStyle(on.wrappedValue ? Theme.accent : Theme.dim)
        }.buttonStyle(.plain)
    }

    private func keep(_ b: Binding<Bool?>) -> Binding<Bool> { Binding(get: { b.wrappedValue != false }, set: { b.wrappedValue = $0 }) }

    @ViewBuilder private func eventRow(_ e: Binding<FamilyDraft.Event>) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack { tick(keep(e.keep)); TextField("What", text: e.title).font(.body.weight(.medium)) }
            if e.wrappedValue.keep != false {
                DatePicker("Day", selection: Binding(get: { ISO.parseDay(e.wrappedValue.date) ?? Date() },
                                                     set: { e.wrappedValue.date = ISO.day($0) }), displayedComponents: .date)
                Toggle("At a time", isOn: Binding(get: { e.wrappedValue.time != nil }, set: { e.wrappedValue.time = $0 ? (e.wrappedValue.time ?? "15:00") : nil }))
                if let t = e.wrappedValue.time {
                    DatePicker("Time", selection: Binding(get: { Self.clock(t) }, set: { e.wrappedValue.time = Self.hhmm($0) }), displayedComponents: .hourAndMinute)
                }
                peoplePicker(e.people)
                if let n = e.wrappedValue.notes, !n.isEmpty { Text(n).font(.caption).foregroundStyle(Theme.dim) }
            }
        }
    }

    @ViewBuilder private func choreRow(_ c: Binding<FamilyDraft.Chore>) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack { tick(keep(c.keep)); TextField("Chore", text: c.title).font(.body.weight(.medium)) }
            if c.wrappedValue.keep != false {
                Picker("How often", selection: Binding(get: { c.wrappedValue.repeat_ ?? "once" }, set: { c.wrappedValue.repeat_ = $0 })) {
                    Text("Once").tag("once"); Text("Every day").tag("daily"); Text("Weekdays").tag("weekdays")
                    Text("Weekends").tag("weekends"); Text("Every week").tag("weekly")
                }
                peoplePicker(c.people)
            }
        }
    }

    /// Who it's for; nobody picked means the whole family.
    @ViewBuilder private func peoplePicker(_ chosen: Binding<[String]?>) -> some View {
        if !people.isEmpty {
            Menu {
                ForEach(people, id: \.self) { p in
                    Button {
                        var now = chosen.wrappedValue ?? []
                        if let i = now.firstIndex(of: p) { now.remove(at: i) } else { now.append(p) }
                        chosen.wrappedValue = now
                    } label: { Label(p, systemImage: (chosen.wrappedValue ?? []).contains(p) ? "checkmark" : "person") }
                }
            } label: {
                Label((chosen.wrappedValue ?? []).isEmpty ? "Everyone" : (chosen.wrappedValue ?? []).joined(separator: ", "), systemImage: "person.2")
                    .font(.subheadline)
            }
        }
    }

    static func clock(_ s: String) -> Date {
        let p = s.split(separator: ":").compactMap { Int($0) }
        return Calendar.current.date(bySettingHour: p.first ?? 15, minute: p.count > 1 ? p[1] : 0, second: 0, of: Date()) ?? Date()
    }
    static func hhmm(_ d: Date) -> String {
        let c = Calendar.current.dateComponents([.hour, .minute], from: d)
        return String(format: "%02d:%02d", c.hour ?? 0, c.minute ?? 0)
    }

    private func save() {
        saving = true
        Task {
            defer { saving = false }
            var done = (events: 0, chores: 0, items: 0), failed: [String] = [], practice = false
            for e in draft.events where e.keep != false && !e.title.trimmingCharacters(in: .whitespaces).isEmpty {
                var b: [String: Any] = ["title": e.title, "kind": e.kind ?? "activity", "date": e.date, "repeat": "once",
                                        "people": (e.people ?? []).isEmpty ? ["all"] : e.people!]
                if let t = e.time { b["time"] = t }
                if let end = e.endDate { b["end_date"] = end }
                if let n = e.notes, !n.isEmpty { b["notes"] = n }
                do { let r: ActionReply = try await HubClient.shared.post("/v1/family/items", b); practice = practice || r.dryRun == true; done.events += 1 }
                catch { failed.append(e.title) }
            }
            for c in draft.chores where c.keep != false && !c.title.trimmingCharacters(in: .whitespaces).isEmpty {
                var b: [String: Any] = ["title": c.title, "kind": "chore", "date": ISO.day(Date()), "repeat": c.repeat_ ?? "once",
                                        "people": (c.people ?? []).isEmpty ? ["all"] : c.people!]
                if let w = c.weekdays, !w.isEmpty { b["weekdays"] = w }
                if let p = c.points { b["points"] = p }
                if let n = c.notes, !n.isEmpty { b["notes"] = n }
                do { let r: ActionReply = try await HubClient.shared.post("/v1/family/items", b); practice = practice || r.dryRun == true; done.chores += 1 }
                catch { failed.append(c.title) }
            }
            if let list = listID ?? lists?.lists.first?.id {
                for (i, t) in draft.shopping.enumerated() where (shopKeep.indices.contains(i) ? shopKeep[i] : true) {
                    let text = t.trimmingCharacters(in: .whitespaces)
                    guard !text.isEmpty else { continue }
                    do { let r: ActionReply = try await HubClient.shared.post("/v1/shopping/\(list)/items", ["text": text]); practice = practice || r.dryRun == true; done.items += 1 }
                    catch { failed.append(text) }
                }
            } else if shopKeep.contains(true) { failed.append("the shopping items (no list in Mealie)") }
            var parts: [String] = []
            if done.events > 0 { parts.append("\(done.events) on the calendar") }
            if done.chores > 0 { parts.append("\(done.chores) \(done.chores == 1 ? "chore" : "chores")") }
            if done.items > 0 { parts.append("\(done.items) on the list") }
            if !failed.isEmpty {
                store.show(parts.isEmpty ? "Nothing was saved" : "Saved \(parts.joined(separator: ", "))",
                           "Couldn't save: \(failed.prefix(3).joined(separator: ", "))", isError: true)
                // Keep only what failed, so the person can try again.
                draft.events.removeAll { e in !failed.contains(e.title) }
                draft.chores.removeAll { c in !failed.contains(c.title) }
                let keptShop = draft.shopping.filter { failed.contains($0.trimmingCharacters(in: .whitespaces)) }
                draft.shopping = keptShop; shopKeep = Array(repeating: true, count: keptShop.count)
                return
            }
            store.show(practice ? "Practice mode: nothing was saved" : "Added \(parts.joined(separator: ", "))")
            if draft.recipe == nil { onSaved() } else { draft.events = []; draft.chores = []; draft.shopping = []; shopKeep = [] }
        }
    }
}

// MARK: - Plan our dinners: a week from the family's recipes, with why, to swap and save

struct DinnerIdea: Codable, Identifiable, Hashable {
    var date: String
    var slug: String?
    var title: String?
    var imageUrl: String?
    var totalTime: String?
    var why: String?
    var id: String { date }
}

struct DinnerIdeas: Codable {
    var by: String?
    var nights: [DinnerIdea]
    var note: String?
    var busy: [String: [String]]?
}

struct DinnerIdeasSheet: View {
    @Environment(HomeStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    let onSaved: () -> Void
    @State private var note = ""
    @State private var ideas: DinnerIdeas?
    @State private var keep: [String: Bool] = [:]
    @State private var shop = true
    @State private var busy = false
    @State private var rolling: String?
    @State private var swapping: DinnerIdea?

    private let quickNotes = ["Quick weeknights", "Something new", "Kid favorites", "No fish", "Meatless Monday"]

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("Anything to keep in mind? (optional)", text: $note)
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack { ForEach(quickNotes, id: \.self) { q in
                            Button(q) { note = note.isEmpty ? q : "\(note), \(q.lowercased())" }.buttonStyle(.bordered).font(.caption)
                        } }
                    }
                    Button { Task { await ask(nil) } } label: {
                        HStack { Spacer(); if busy && rolling == nil { ProgressView() } else { Label(ideas == nil ? "Plan the empty nights" : "Plan again", systemImage: "wand.and.stars").bold() }; Spacer() }
                    }.disabled(busy)
                } footer: { Text("Picks from your recipes: not made lately, a favorite now and then, quick ones on busy evenings from the calendar.") }

                if let ideas {
                    if let n = ideas.note { Section { Label(n, systemImage: "info.circle").font(.caption).foregroundStyle(Theme.dim) } }
                    if ideas.nights.isEmpty {
                        Section { Text("Every night this week is already planned.").foregroundStyle(Theme.dim) }
                    } else {
                        Section("Dinners") { ForEach(ideas.nights) { n in row(n) } }
                        Section {
                            Toggle("Add the ingredients to the shopping list", isOn: $shop)
                            Button { save() } label: {
                                HStack { Spacer(); if busy && rolling == nil { ProgressView() } else { Text("Save \(kept.count) \(kept.count == 1 ? "dinner" : "dinners")").bold() }; Spacer() }
                            }.disabled(busy || kept.isEmpty)
                        } footer: { Text("Untick a night to leave it empty. Nothing is saved until you tap Save.") }
                    }
                }
            }
            .navigationTitle("Plan our dinners")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } } }
            .sheet(item: $swapping) { n in
                RecipePicker(title: dayName(n.date)) { choice in
                    switch choice {
                    case .recipe(let slug): Task { await swap(n.date, to: slug) }
                    case .note(let t): replace(n.date) { $0.slug = nil; $0.title = t; $0.imageUrl = nil; $0.totalTime = nil; $0.why = nil }
                    case .clear: keep[n.date] = false
                    }
                }
            }
        }
    }

    private var kept: [DinnerIdea] { (ideas?.nights ?? []).filter { keep[$0.date] != false && ($0.slug != nil || $0.title != nil) } }

    @ViewBuilder private func row(_ n: DinnerIdea) -> some View {
        let on = keep[n.date] != false
        HStack(spacing: 10) {
            Button { keep[n.date] = !on } label: {
                Image(systemName: on ? "checkmark.circle.fill" : "circle").foregroundStyle(on ? Theme.accent : Theme.dim)
            }.buttonStyle(.plain)
            VStack(spacing: 0) {
                Text(dayName(n.date).uppercased()).font(.caption2.weight(.bold)).foregroundStyle(Theme.dim)
                Text(ISO.parseDay(n.date).map { "\(Calendar.current.component(.day, from: $0))" } ?? "").font(.headline)
            }.frame(width: 38)
            HubImage(path: n.imageUrl) { Theme.card2.overlay(Image(systemName: "fork.knife").foregroundStyle(Theme.dim)) }
                .frame(width: 44, height: 44).clipShape(RoundedRectangle(cornerRadius: 9))
            VStack(alignment: .leading, spacing: 2) {
                Text(n.title ?? "Dinner").font(.body.weight(.medium)).foregroundStyle(on ? Theme.fg : Theme.dim)
                if let w = n.why { Text(w).font(.caption).foregroundStyle(Theme.dim) }
                if let busyNight = ideas?.busy?[n.date]?.first { Text(busyNight).font(.caption2).foregroundStyle(.orange) }
            }
            Spacer()
            if rolling == n.date { ProgressView() }
        }
        .swipeActions(edge: .trailing) {
            Button { Task { await ask(n.date) } } label: { Label("Another", systemImage: "dice") }.tint(Theme.accent)
            Button { swapping = n } label: { Label("Choose", systemImage: "list.bullet") }
        }
        .contextMenu {
            Button { Task { await ask(n.date) } } label: { Label("Suggest another", systemImage: "dice") }
            Button { swapping = n } label: { Label("Choose a recipe", systemImage: "list.bullet") }
            Button { replace(n.date) { $0.slug = nil; $0.title = "Leftovers"; $0.imageUrl = nil; $0.why = nil } } label: { Label("Leftovers", systemImage: "refrigerator") }
            Button { replace(n.date) { $0.slug = nil; $0.title = "Eating out"; $0.imageUrl = nil; $0.why = nil } } label: { Label("Eating out", systemImage: "takeoutbag.and.cup.and.straw") }
        }
    }

    private func dayName(_ s: String) -> String {
        guard let d = ISO.parseDay(s) else { return s }
        if Calendar.current.isDateInToday(d) { return "Today" }
        return d.formatted(.dateTime.weekday(.abbreviated))
    }

    private func replace(_ date: String, _ change: (inout DinnerIdea) -> Void) {
        guard let i = ideas?.nights.firstIndex(where: { $0.date == date }) else { return }
        change(&ideas!.nights[i]); keep[date] = true
    }

    /// The whole week, or one night again (the others' picks are left out so it doesn't repeat them).
    private func ask(_ night: String?) async {
        busy = true; rolling = night
        defer { busy = false; rolling = nil }
        var body: [String: Any] = ["days": 7]
        if !note.isEmpty { body["note"] = note }
        if let night {
            body["nights"] = [night]
            body["exclude"] = (ideas?.nights ?? []).compactMap(\.slug)
        }
        do {
            let raw = try await HubClient.shared.raw("POST", "/v1/meals/plan/ideas", body: try JSONSerialization.data(withJSONObject: body), timeout: 35)
            let got = try HubClient.decoder.decode(DinnerIdeas.self, from: raw)
            if let night, let fresh = got.nights.first(where: { $0.date == night }) {
                replace(night) { $0 = fresh }
            } else if night == nil {
                ideas = got; keep = [:]
            } else { store.show("No other recipe fits that night") }
        } catch { store.show(error.localizedDescription, isError: true) }
    }

    private func swap(_ date: String, to slug: String) async {
        let r: Recipe? = await hubQuiet("meals/recipes/\(slug)", { try await HubClient.shared.get("/v1/meals/recipes/\(slug)", as: Recipe.self) })
        replace(date) { $0.slug = slug; $0.title = r?.title ?? slug; $0.imageUrl = r?.imageUrl; $0.totalTime = r?.totalTime; $0.why = "Your pick" }
    }

    private func save() {
        busy = true
        Task {
            defer { busy = false }
            let nights: [[String: Any]] = kept.map { n in n.slug.map { ["date": n.date, "slug": $0] } ?? ["date": n.date, "title": n.title ?? ""] }
            do {
                struct R: Decodable { var message: String?; var dryRun: Bool? }
                let r: R = try await HubClient.shared.post("/v1/meals/plan/save", ["nights": nights, "shop": shop])
                store.show(r.dryRun == true ? "Practice mode: nothing was saved" : (r.message ?? "Saved"))
                await store.loadHome()
                dismiss(); onSaved()
            } catch { store.show(error.localizedDescription, isError: true) }
        }
    }
}
