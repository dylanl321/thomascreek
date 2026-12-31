import Foundation

// Shapes the hub sends. Keys arrive in snake_case and are converted to camelCase by HubClient.decoder,
// including keys inside free-form `state` dictionaries ("target_temp" becomes "targetTemp").

// MARK: - Free-form JSON

enum JSONValue: Codable, Hashable {
    case string(String), number(Double), bool(Bool), object([String: JSONValue]), array([JSONValue]), null

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() { self = .null }
        else if let b = try? c.decode(Bool.self) { self = .bool(b) }
        else if let n = try? c.decode(Double.self) { self = .number(n) }
        else if let s = try? c.decode(String.self) { self = .string(s) }
        else if let a = try? c.decode([JSONValue].self) { self = .array(a) }
        else { self = .object(try c.decode([String: JSONValue].self)) }
    }

    func encode(to encoder: Encoder) throws {
        var c = encoder.singleValueContainer()
        switch self {
        case .string(let s): try c.encode(s)
        case .number(let n): try c.encode(n)
        case .bool(let b): try c.encode(b)
        case .object(let o): try c.encode(o)
        case .array(let a): try c.encode(a)
        case .null: try c.encodeNil()
        }
    }

    var bool: Bool? { if case .bool(let b) = self { b } else if case .number(let n) = self { n != 0 } else { nil } }
    var double: Double? { if case .number(let n) = self { n } else if case .string(let s) = self { Double(s) } else { nil } }
    var string: String? {
        switch self {
        case .string(let s): s
        case .number(let n): n == n.rounded() ? String(Int(n)) : String(n)
        case .bool(let b): b ? "true" : "false"
        default: nil
        }
    }
    var array: [JSONValue]? { if case .array(let a) = self { a } else { nil } }
    var object: [String: JSONValue]? { if case .object(let o) = self { o } else { nil } }

    /// Plain Foundation value for a request body. The decoder camel-cased every key on the way in
    /// (`timer_min` became `timerMin`), so keys go back to snake_case for the hub.
    var hubBody: Any {
        switch self {
        case .string(let s): s
        case .number(let n): n == n.rounded() && abs(n) < 1e15 ? Int(n) as Any : n
        case .bool(let b): b
        case .null: NSNull()
        case .array(let a): a.map(\.hubBody)
        case .object(let o): Dictionary(uniqueKeysWithValues: o.map { (Self.snake($0.key), $0.value.hubBody) })
        }
    }

    static func snake(_ key: String) -> String {
        var out = ""
        for ch in key {
            if ch.isUppercase { out += "_" + ch.lowercased() } else { out.append(ch) }
        }
        return out
    }
}

// MARK: - Smart "Right now" cards (chosen by the hub)

struct SmartCard: Codable, Hashable, Identifiable {
    var id: String
    var rule: String
    var priority: Int
    var tint: String
    var symbol: String
    var eyebrow: String
    var title: String
    var detail: String?
    var items: [Item]?
    var image: String?
    var emoji: String?
    var ref: String?
    var why: String?
    var style: String?
    var buttons: [Button]

    /// `level` (optional): "bad", "warn" or "more", so each line's dot says how serious that line is.
    struct Item: Codable, Hashable { var title: String; var value: String?; var url: String?; var level: String? }

    struct Button: Codable, Hashable {
        var title: String
        var kind: String          // action | open | call | done
        var primary: Bool?
        var action: String?
        var target: String?
        var params: JSONValue?
        var secure: Bool?
        var url: String?
        var method: String?
        var path: String?
        var done: String?
    }
}

struct SmartList: Codable { var cards: [SmartCard]; var weather: HomeSnapshot.Weather?; var plan: HomePlan? }

/// How the house brain arranged this person's Home right now (hub/brain/layout.py). Nil from an older hub.
/// `source` is "ai" when the brain arranged it, "default" (the person's own order) or "off" (they switched it off).
/// Sections with `show == false` sit under "Show everything"; a `note` means the service behind it is down.
struct HomePlan: Codable, Hashable {
    var source: String
    var home: String?
    var sections: [Section]
    var cardsShown: Int?
    var why: String?
    var generatedAt: String?
    /// `pinned`: shown whatever the person's own settings say (Right now while a safety card is up).
    struct Section: Codable, Hashable { var id: String; var show: Bool; var note: String?; var pinned: Bool? }

    var arranged: Bool { source == "ai" }
    func note(_ id: String) -> String? { sections.first { $0.id == id }?.note }
}

// MARK: - Who am I

enum Role: String, Codable {
    case admin, adult, child, guest, pending, tablet
    var isGrownUp: Bool { self == .admin || self == .adult || self == .tablet }
}

enum UIStyle: String, Codable {
    case standard, kid, little
}

struct Person: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var role: Role?
    var avatar: String?
    var color: String?
    var home: Bool?
    var uiStyle: UIStyle?
    var accessUntil: String?
    var area: String?
}

struct Me: Codable, Hashable {
    var person: Person
    var role: Role
    var capabilities: [String]
    var device: DeviceInfo?
    var remoteUrl: String?
    var atHome: Bool?
    /// The hub is in practice mode: it reads real data but every change is pretend.
    var dryRun: Bool?
    var child: ChildInfo?
    var guest: GuestInfo?
    /// Bumped by the hub whenever this person's settings or favorites change (on any of their devices).
    var settingsVersion: Int?
    /// Set while Dylan is looking at the app as someone else ("View as").
    var preview: PreviewInfo?

    struct PreviewInfo: Codable, Hashable { var personId: String?; var by: String? }
    struct DeviceInfo: Codable, Hashable { var id: String; var name: String?; var status: String? }
    struct ChildInfo: Codable, Hashable {
        var roomId: String?
        var tvDeviceId: String?
        var internet: Internet?
        struct Internet: Codable, Hashable { var paused: Bool; var until: String?; var reason: String? }
    }
    struct GuestInfo: Codable, Hashable {
        var wifiSsid: String?
        var wifiPassword: String?
        var hostName: String?
        var guidance: [Guidance]?
        struct Guidance: Codable, Hashable, Identifiable { var icon: String?; var title: String; var detail: String; var id: String { title } }
    }

    func can(_ c: Capability) -> Bool { role == .admin || capabilities.contains(c.rawValue) }
    /// Reading history is separate from operating doors. Respect the hub's explicit grants and denials.
    var canReadDoorHistory: Bool { capabilities.contains(Capability.activity.rawValue) }
    var style: UIStyle { person.uiStyle ?? (role == .child ? .kid : .standard) }
    var firstName: String { String(person.name.split(separator: " ").first ?? Substring(person.name)) }
}

/// The capability strings the hub returns in /v1/me. The app hides anything not granted; the hub refuses it anyway.
enum Capability: String {
    case lightsAll = "lights.all", lightsOwnRoom = "lights.own_room"
    case climateAll = "climate.all", climateOwnRoom = "climate.own_room"
    case doors, cameras, appliances
    case mediaAll = "media.all", mediaOwnTV = "media.own_tv", mediaRequest = "media.request", mediaApprove = "media.approve"
    case pipeline
    case holidayFull = "holiday.full", holidayLooks = "holiday.looks", holidayPick = "holiday.pick"
    case familyEdit = "family.edit", familyView = "family.view", shoppingAdd = "shopping.add"
    case choresManage = "chores.manage", choresDo = "chores.do"
    case inventoryEdit = "inventory.edit", inventorySearch = "inventory.search"
    case networkManage = "network.manage", networkAsk = "network.ask"
    case systems, people, activity
    case tripsView = "trips.view", tripsPlan = "trips.plan"
    case guests
    case remotesSetup = "remotes.setup"
    case homeLayout = "home.layout"     // hide devices for everyone, set up rooms (admin)
}

// MARK: - The house snapshot (GET /v1/home)

struct HomeSnapshot: Codable, Hashable {
    var generatedAt: String?
    var status: HouseStatus
    var people: [Person]?
    var modes: [Mode]?
    var floors: [Floor]?
    var rooms: [Room]?
    /// Rooms House draws as one place (the basement). Nil from an older hub, or when this person sees too few of them.
    var groups: [RoomGroup]?
    var devices: [DeviceItem]?
    var cameras: [Camera]?
    var nowPlaying: [NowPlaying]?
    var today: Today?
    var systems: Systems?
    var seasonal: Seasonal?
    var weather: Weather?
    var smart: [SmartCard]?
    /// The house brain's arrangement of this person's Home (sections, how many cards). Nil from an older hub.
    var plan: HomePlan?
    /// 3D printers (the workshop), when this person may see them.
    var printers: [PrinterSummary]?
    /// Real appliances (fridge, ovens, dishwasher, washer, dryer, vacuum), one per device, for people with "appliances".
    var appliances: [Appliance]?
    /// What each house feature has behind it ("inventory", "workshop", "youtube", "recipes"). Nil from an older hub.
    var features: [String: Feature]?
    /// Which mode the house is in and why (hub housemode.py). Nil from an older hub and for a guest.
    var houseMode: HouseModeNow?
    /// What the hub's editor held back for this person and why (expired, merged, fixed itself…). Omitted when nothing was.
    var handled: Handled?

    /// The hub's word on one feature: `hidden` means leave its tile out; `detail` is the tile's line.
    struct Feature: Codable, Hashable {
        var state: String           // ready, empty, setup, off
        var title: String?
        var detail: String?
        var count: Int?
        var hidden: Bool?
        var keys: [String]?
        var isSetup: Bool { state == "setup" }
    }
    /// A feature's tile shows unless the hub says to hide it (an older hub says nothing: show it as before).
    func shows(_ id: String) -> Bool { features?[id]?.hidden != true }
    func feature(_ id: String) -> Feature? { features?[id] }

    struct HouseStatus: Codable, Hashable {
        var level: String
        var line: String
        var items: [StatusItem]?
        /// The hub's live link to Home Assistant is up (nil from an older hub).
        var haLive: Bool?
        /// Every problem is already on the "Needs you" card on this screen: the strip has nothing of its own to say.
        var covered: Bool?
    }
    struct StatusItem: Codable, Hashable, Identifiable {
        var id: String
        var level: String
        var title: String
        var detail: String?
        var deviceId: String?
        var action: String?
        var actionTitle: String?
        var ref: String?
    }
    struct Seasonal: Codable, Hashable { var holidayLights: Bool? }
    struct Weather: Codable, Hashable {
        var temp: Double?; var condition: String?; var symbol: String?
        var high: Double?; var low: Double?; var sunset: String?; var sunrise: String?
        /// Cloud cover 0-100, and the house's location rounded to 0.1 degree (for the sun in the dollhouse).
        var clouds: Double?; var lat: Double?; var lon: Double?
        /// The most serious official alert for the house (warnings only for children).
        var alert: AlertRef?; var alertCount: Int?
        /// True just after the hub starts, before the first forecast arrives.
        var pending: Bool?
        /// What to draw of it at the top of Home. Nil from an older hub: Home keeps its picture as it is.
        var sky: SkyWeather?
        /// `when`: "From Sun 1 am until 9 am" before it starts, then "Until 9 am".
        struct AlertRef: Codable, Hashable { var id: String; var event: String; var level: String; var when: String? }
    }

    var generated: Date? { generatedAt.flatMap(ISO.parse) }
    func device(_ id: String?) -> DeviceItem? { id.flatMap { i in devices?.first { $0.id == i } } }
    func room(_ id: String?) -> Room? { id.flatMap { i in rooms?.first { $0.id == i } } }
    func devices(in room: Room) -> [DeviceItem] { room.deviceIds.compactMap { device($0) } }
    func devices(kind: DeviceKind) -> [DeviceItem] { (devices ?? []).filter { $0.kind == kind } }

    func group(_ id: String) -> RoomGroup? { groups?.first { $0.id == id } }
    func rooms(in group: RoomGroup) -> [Room] { group.roomIds.compactMap { room($0) } }
    /// The group a 3D room belongs to: by the model's own id, or by the room it shows.
    func group(ofModel id: String, room: String?) -> RoomGroup? {
        groups?.first { g in (g.modelIds ?? []).contains(id) || g.roomIds.contains(room ?? "") }
    }

    /// The House page's rooms, floor by floor. A group is one tile, where its first room would stand, and only once
    /// even when its rooms are spread over floors.
    var roomSections: [RoomSection] {
        let all = rooms ?? []
        var sections = (floors ?? []).map { f in (id: f.id, title: f.name, rooms: f.roomIds.compactMap { room($0) }) }
        if sections.isEmpty { sections = [(id: "rooms", title: "Rooms", rooms: all)] }
        var shown = Set<String>()
        var out: [RoomSection] = []
        for s in sections {
            var tiles: [RoomSection.Tile] = []
            for r in s.rooms {
                guard let g = groups?.first(where: { $0.roomIds.contains(r.id) }) else { tiles.append(.room(r)); continue }
                if shown.insert(g.id).inserted { tiles.append(.group(g)) }
            }
            if !tiles.isEmpty { out.append(RoomSection(id: s.id, title: s.title, tiles: tiles)) }
        }
        // A group whose rooms stand on no floor still gets its tile.
        for g in groups ?? [] where !shown.contains(g.id) {
            out.append(RoomSection(id: "group:" + g.id, title: g.name, tiles: [.group(g)]))
        }
        return out
    }
}

/// Rooms shown as one place (`/v1/home` `groups`, hub/roomgroups.py). The rooms themselves stay as they are.
struct RoomGroup: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var symbol: String?
    var summary: String?
    var roomIds: [String]
    /// The hub's own 3D rooms that go with them.
    var modelIds: [String]?
}

/// One heading on the House page with its tiles.
struct RoomSection: Hashable, Identifiable {
    enum Tile: Hashable, Identifiable {
        case room(Room), group(RoomGroup)
        var id: String {
            switch self {
            case .room(let r): "room:" + r.id
            case .group(let g): "group:" + g.id
            }
        }
    }
    var id: String
    var title: String
    var tiles: [Tile]
    /// The tile says it already: a floor that is all one group needs no heading of its own.
    var needsTitle: Bool {
        if tiles.count == 1, case .group = tiles[0] { return false }
        return true
    }
}

struct Mode: Codable, Hashable, Identifiable { var id: String; var name: String; var symbol: String?; var active: Bool? }

/// The house mode (GET /v1/house/mode, /v1/home `house_mode`, event `house_mode`): morning rush, school day, home day,
/// dinner, wind-down, bedtime, away or guests over. It changes what screens show, never a device. A grown-up gets
/// `choices` and may get `suggest`: one of the house's own modes to run by hand (the hub never runs it).
struct HouseModeNow: Codable, Hashable {
    var id: String
    var name: String
    var symbol: String?
    var why: String?
    var source: String?          // auto, set (picked by a person), mode (a manual mode ran)
    var by: String?
    var until: String?
    var next: Next?
    var canSet: Bool?
    var choices: [Choice]?
    var suggest: Suggest?

    struct Next: Codable, Hashable { var id: String; var name: String; var at: String?; var clock: String? }
    struct Choice: Codable, Hashable, Identifiable { var id: String; var name: String; var symbol: String? }
    struct Suggest: Codable, Hashable { var modeId: String; var name: String; var symbol: String?; var line: String? }

    var picked: Bool { source == "set" || source == "mode" }
    /// An event carries only the mode; keep the choices and suggestion the last full answer gave.
    func merged(into old: HouseModeNow?) -> HouseModeNow {
        var out = self
        out.canSet = canSet ?? old?.canSet
        out.choices = choices ?? old?.choices
        if out.id != old?.id { out.suggest = suggest } else { out.suggest = suggest ?? old?.suggest }
        return out
    }
}
/// `/v1/home` and `/v1/smart` `handled`: cards the editor held back. `by` is expire, merge, fix, devices, mode, learn or place.
struct Handled: Codable, Hashable {
    var count: Int
    var items: [Item]?
    struct Item: Codable, Hashable, Identifiable { var id: String; var rule: String?; var title: String; var by: String?; var reason: String? }
}
struct HouseModeReply: Codable, Hashable { var ok: Bool?; var message: String?; var houseMode: HouseModeNow? }
struct Floor: Codable, Hashable, Identifiable { var id: String; var name: String; var roomIds: [String] }

struct Room: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var floorId: String?
    var symbol: String?
    var summary: String?
    var favorite: Bool?
    var deviceIds: [String]
    /// The room's Home Assistant scenes this person may run, in the room's saved order.
    var scenes: [RoomScene]?
}

struct RoomScene: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var icon: String?
    /// Only in the room editor.
    var hidden: Bool?
}

/// One real appliance: Home Assistant splits each into many sensors; the hub folds them into one card.
struct Appliance: Codable, Hashable, Identifiable {
    var id: String
    var type: String
    var name: String
    var symbol: String?
    var roomId: String?
    var status: String?
    var running: Bool?
    var available: Bool?
    var doorOpen: Bool?
    var parts: [Part]?
    /// The oven entity, for appliances the Kitchen page can drive.
    var ovenId: String?
    var maker: String?
    var model: String?
    var hidden: Bool?
    struct Part: Codable, Hashable, Identifiable { var id: String; var name: String; var value: String }
    var isAvailable: Bool { available ?? true }
}

enum DeviceKind: String, Codable {
    case light, fan, `switch`, climate, lock, garage, media, speaker, camera, sensor, vacuum, oven, printer, valve, shower, select, unknown
    init(from decoder: Decoder) throws {
        let raw = try decoder.singleValueContainer().decode(String.self)
        self = DeviceKind(rawValue: raw) ?? .unknown
    }
}

struct DeviceItem: Codable, Hashable, Identifiable {
    var id: String
    var kind: DeviceKind
    var name: String
    var roomId: String?
    var state: [String: JSONValue]
    var updatedAt: String?
    var available: Bool?
    var actions: [String]?

    /// State keys may arrive camelCase or snake_case (dictionary keys aren't always converted by the decoder),
    /// so look up both: d["targetTemp"] also finds "target_temp".
    subscript(_ key: String) -> JSONValue? { state[key] ?? state[Self.snake(key)] }
    static func snake(_ key: String) -> String {
        key.reduce(into: "") { out, ch in
            if ch.isUppercase { out += "_" + ch.lowercased() } else { out.append(ch) }
        }
    }
    var isOn: Bool { state["on"]?.bool ?? (state["state"]?.string == "on") }
    var brightness: Double? { state["brightness"]?.double }
    /// The hub filters actions for this person and room. A visible tile alone doesn't grant control.
    var canSetRoomLight: Bool {
        kind == .light && isAvailable && self["available"]?.bool != false && actions?.contains("light.set") == true
    }
    var isAvailable: Bool { available ?? true }
    var updated: Date? { updatedAt.flatMap(ISO.parse) }
}

/// A Frigate camera. Width and height are its real frame size, so very wide (panoramic or dual-lens)
/// cameras are shown at their true shape instead of being cropped to 16:9.
struct Camera: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var roomId: String?
    var snapshotUrl: String?
    var updatedAt: String?
    var event: String?
    var width: Double?
    var height: Double?
    var online: Bool?
    var lastEvent: LastEvent?
    struct LastEvent: Codable, Hashable { var label: String; var start: String }

    var aspect: Double {
        guard let w = width, let h = height, w > 0, h > 0 else { return 16 / 9 }
        return min(max(w / h, 0.5), 5)
    }
    /// Wider than about 2:1, worth a full-width row.
    var isWide: Bool { aspect > 2.1 }
}

struct NowPlaying: Codable, Hashable, Identifiable {
    var deviceId: String
    var roomId: String?
    var title: String
    var subtitle: String?
    var artUrl: String?
    var state: String?
    var progress: Double?
    var volume: Double?
    var id: String { deviceId }
}

extension NowPlaying {
    /// A player may not say what is on. That must never cost the phone the rest of the house, so a missing title gets a word.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        deviceId = try c.decode(String.self, forKey: .deviceId)
        roomId = try c.decodeIfPresent(String.self, forKey: .roomId)
        title = try c.decodeIfPresent(String.self, forKey: .title) ?? "Playing"
        subtitle = try c.decodeIfPresent(String.self, forKey: .subtitle)
        artUrl = try c.decodeIfPresent(String.self, forKey: .artUrl)
        state = try c.decodeIfPresent(String.self, forKey: .state)
        progress = try c.decodeIfPresent(Double.self, forKey: .progress)
        volume = try c.decodeIfPresent(Double.self, forKey: .volume)
    }
}

struct Today: Codable, Hashable {
    var events: [CalendarEvent]?
    var dinner: Dinner?
}
struct CalendarEvent: Codable, Hashable, Identifiable {
    var id: String?
    var title: String
    var start: String
    var end: String?
    var who: String?
    var allDay: Bool?
    var location: String?
    var stableID: String { id ?? "\(title)-\(start)" }
    /// Calendars often send all-day events as a bare date or as midnight-to-midnight without the flag.
    var isAllDay: Bool {
        // The board's export marks timed-looking midnight tasks all_day=false, so only trust `true`.
        if allDay == true { return true }
        if start.count <= 10 { return true }
        guard let s = ISO.parse(start) else { return false }
        let cal = Calendar.current
        guard cal.component(.hour, from: s) == 0, cal.component(.minute, from: s) == 0 else { return false }
        guard let e = end.flatMap(ISO.parse) else { return true }
        let hours = e.timeIntervalSince(s) / 3600
        let rest = hours.truncatingRemainder(dividingBy: 24)
        return hours <= 0 || (hours >= 23 && (rest < 1 || rest > 23))
    }
}
struct Dinner: Codable, Hashable { var title: String; var imageUrl: String?; var emoji: String?; var recipeId: String? }

struct Systems: Codable, Hashable {
    var storage: [Pool]?
    var apps: Apps?
    var internet: Internet?
    var backups: Backups?
    struct Pool: Codable, Hashable, Identifiable {
        var name: String; var usedPct: Double?; var sizeTb: Double?; var scrubPct: Double?; var healthy: Bool?; var status: String?
        var id: String { name }
        var used: Double { usedPct ?? 0 }
    }
    struct Apps: Codable, Hashable { var total: Int?; var crashed: Int; var updates: Int?; var crashedNames: [String]? }
    struct Internet: Codable, Hashable { var up: Bool; var latencyMs: Double?; var downMbps: Double?; var since: String? }
    struct Backups: Codable, Hashable { var ok: Bool; var last: String? }
}

// MARK: - Inbox, requests, chores, media

struct InboxItem: Codable, Hashable, Identifiable {
    var id: String
    var t: Double
    var level: String?
    var cat: String
    var title: String
    var body: String
    var actions: [InboxAction]?
    var ref: String?
    var acked: Bool?

    struct InboxAction: Codable, Hashable, Identifiable { var id: String; var title: String; var destructive: Bool? }
    enum CodingKeys: String, CodingKey { case id, t, level, cat, title, body, actions, ref, acked }
    var date: Date { Date(timeIntervalSince1970: t) }
    var bucket: InboxLevel { InboxLevel(rawValue: level ?? "fyi") ?? .fyi }
}

extension InboxItem {
    /// The hub sends `t` as an ISO time ("2026-11-17T05:57:50.003882+00:00") and `body` may be null; a copy the
    /// app saved itself has `t` in seconds. Both decode (#206 found the ISO form failing the whole inbox).
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        if let seconds = try? c.decode(Double.self, forKey: .t) {
            t = seconds
        } else {
            let text = try c.decode(String.self, forKey: .t)
            guard let when = ISO.parse(ISO.millis(text)) else {
                throw DecodingError.dataCorruptedError(forKey: .t, in: c, debugDescription: "not a time: \(text)")
            }
            t = when.timeIntervalSince1970
        }
        level = try c.decodeIfPresent(String.self, forKey: .level)
        cat = try c.decodeIfPresent(String.self, forKey: .cat) ?? "other"
        title = try c.decode(String.self, forKey: .title)
        body = try c.decodeIfPresent(String.self, forKey: .body) ?? ""
        actions = try c.decodeIfPresent([InboxAction].self, forKey: .actions)
        ref = try c.decodeIfPresent(String.self, forKey: .ref)
        acked = try c.decodeIfPresent(Bool.self, forKey: .acked)
    }
}
enum InboxLevel: String, CaseIterable {
    case actNow = "act_now", decision, maintenance, fyi
    var title: String {
        switch self { case .actNow: "Act now"; case .decision: "Needs a decision"; case .maintenance: "Maintenance"; case .fyi: "FYI" }
    }
}
struct InboxList: Codable { var items: [InboxItem] }

struct MediaRequest: Codable, Hashable, Identifiable {
    var id: String
    var title: String
    var posterUrl: String?
    var who: String?
    var status: String
    var progress: Double?
    var createdAt: String?
    var kind: String?
    var text: String?
    var waiting: Bool { status == "waiting" }
}
struct RequestList: Codable { var items: [MediaRequest] }

struct MediaItem: Codable, Hashable, Identifiable {
    var id: String
    var title: String
    var year: Int?
    var kind: String?
    var posterUrl: String?
    var rating: String?
    var summary: String?
    var progress: Double?
    /// The hub's line under an episode's card ("S2 E5 · The Name"); nil for a film or a show.
    var subtitle: String?
    /// For an episode: its show (name and Plex id), so Continue watching can open the show's episodes.
    var show: String?
    var showId: String?
    var season: Int?
    var episode: Int?
    var episodeTitle: String?
    var viewOffsetS: Int?
    var durationS: Int?
}
struct MediaList: Codable { var items: [MediaItem]; var requestable: [MediaItem]? }

/// A child's chores. Decoding is forgiving because the family board's own shape passes through the hub.
struct ChoreBoard: Codable, Hashable {
    var person: String?
    var personId: String?
    var points: Int
    var streak: Int?
    var goal: Int?
    var items: [Chore]
    var rewards: [Reward]?
    struct Chore: Codable, Hashable, Identifiable {
        var id: String; var title: String; var icon: String?; var done: Bool; var points: Int?; var who: String?
        /// Done, waiting for a parent to check it.
        var waiting: Bool = false
        /// Another chore comes first.
        var locked: Bool = false
        var time: String?
        var word: String?
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: AnyKey.self)
            id = c.string("id") ?? UUID().uuidString
            title = c.string("title") ?? c.string("name") ?? "Chore"
            icon = c.string("icon") ?? c.string("emoji")
            done = c.bool("done") ?? c.bool("completed") ?? c.bool("isDone") ?? false
            points = c.int("points") ?? c.int("value")
            who = c.string("who")
            waiting = c.bool("waiting") ?? false
            locked = c.bool("locked") ?? false
            time = c.string("time")
            word = c.string("word")
        }
    }
    struct Reward: Codable, Hashable, Identifiable {
        var id: String; var title: String; var icon: String?; var cost: Int; var available: Bool?
        init(from decoder: Decoder) throws {
            let c = try decoder.container(keyedBy: AnyKey.self)
            id = c.string("id") ?? UUID().uuidString
            title = c.string("title") ?? c.string("name") ?? "Reward"
            icon = c.string("icon") ?? c.string("emoji")
            cost = c.int("cost") ?? c.int("points") ?? 0
            available = c.bool("available")
        }
    }
    var doneCount: Int { items.filter(\.done).count }
    var date: String?

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: AnyKey.self)
        if let name = c.string("person") { person = name }
        else if let p = try? c.nestedContainer(keyedBy: AnyKey.self, forKey: AnyKey("person")) {
            person = p.string("name"); personId = p.string("id")
        }
        points = c.int("points") ?? c.int("balance") ?? 0
        streak = c.int("streak")
        goal = c.int("goal")
        date = c.string("date")
        items = (try? c.decode([Chore].self, forKey: AnyKey("items"))) ?? (try? c.decode([Chore].self, forKey: AnyKey("chores"))) ?? []
        rewards = (try? c.decode([Reward].self, forKey: AnyKey("rewards")))
    }
}

/// Keyed access to JSON whose exact shape we don't control.
struct AnyKey: CodingKey {
    var stringValue: String; var intValue: Int?
    init(_ s: String) { stringValue = s }
    init?(stringValue: String) { self.stringValue = stringValue }
    init?(intValue: Int) { self.stringValue = String(intValue); self.intValue = intValue }
}

extension KeyedDecodingContainer where K == AnyKey {
    func string(_ k: String) -> String? {
        if let s = try? decodeIfPresent(String.self, forKey: AnyKey(k)) { return s }
        if let i = try? decodeIfPresent(Int.self, forKey: AnyKey(k)) { return String(i) }
        return nil
    }
    func int(_ k: String) -> Int? {
        if let i = try? decodeIfPresent(Int.self, forKey: AnyKey(k)) { return i }
        if let d = try? decodeIfPresent(Double.self, forKey: AnyKey(k)) { return Int(d) }
        return nil
    }
    func bool(_ k: String) -> Bool? { try? decodeIfPresent(Bool.self, forKey: AnyKey(k)) }
}

struct ShoppingLists: Codable, Hashable {
    var lists: [ShoppingList]
    struct ShoppingList: Codable, Hashable, Identifiable { var id: String; var name: String; var items: [Item] }
    struct Item: Codable, Hashable, Identifiable { var id: String; var text: String; var done: Bool }
}

struct MealWeek: Codable, Hashable {
    var items: [Day]
    struct Day: Codable, Hashable, Identifiable {
        var date: String; var meal: String?; var title: String?; var emoji: String?; var imageUrl: String?; var slug: String?
        var id: String { "\(date)-\(meal ?? "")-\(title ?? "")" }
    }
}
struct Recipe: Codable, Hashable {
    var id: String
    var title: String
    var imageUrl: String?
    var totalTime: String?
    var servings: String?
    var ingredients: [String]
    var steps: [String]
    var slug: String?
    var oven: OvenPlan?
    var favorite: Bool?
    var tags: [String]?
    var sections: [String]?
    var description: String?
    var sourceUrl: String?
    var prepTime: String?
    var cookTime: String?
}

/// The oven setting the hub found in (or saved with) a recipe.
struct OvenPlan: Codable, Hashable {
    var mode: String
    var temp: Int?
    var minutes: Int?
    var quote: String?
    var title: String?
    var saved: Bool?
    var summary: String {
        var s = temp.map { "\($0)° \(mode.lowercased())" } ?? mode
        if let m = minutes { s += " · \(m) min" }
        return s
    }
}

struct InventoryItem: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var location: String?
    var detail: String?
    var lastService: String?
}
struct InventoryList: Codable { var items: [InventoryItem] }

struct ActivityEntry: Codable, Hashable, Identifiable {
    var id: String
    var t: Double
    var who: String?
    var personId: String?
    /// What the row opens (thomascreek://device/lock.front_door, /doors, /person/<id>).
    var ref: String?
    var action: String?
    var target: String?
    var outcome: String?
    var detail: String?
    var source: String?
    var date: Date { Date(timeIntervalSince1970: t) }
    /// "Opened the large garage door" style line.
    var what: String { detail ?? [action.map(Self.verb), target.map(Self.thing)].compactMap { $0 }.joined(separator: " ") }

    /// "camera.view" -> "Watched", "lock.unlock" -> "Unlocked"; unknown codes become readable words.
    static func verb(_ code: String) -> String {
        let known = ["camera.view": "Watched", "camera.pass": "Watched", "lock.unlock": "Unlocked", "lock.lock": "Locked",
                     "garage.open": "Opened", "garage.close": "Closed", "light.on": "Turned on", "light.off": "Turned off",
                     "media.command": "Used the remote for", "scene.run": "Ran", "mode.run": "Switched to",
                     "device.approve": "Approved", "device.revoke": "Removed", "enroll": "Joined", "login": "Signed in"]
        if let k = known[code] { return k }
        let last = code.split(separator: ".").last.map(String.init) ?? code
        return last.replacingOccurrences(of: "_", with: " ").capitalized
    }
    /// "camera.140_driveway" -> "Driveway", "light.kitchen_main" -> "Kitchen Main".
    static func thing(_ code: String) -> String {
        guard !code.contains(" ") else { return code }
        var last = code.split(separator: ".").last.map(String.init) ?? code
        if let r = last.range(of: #"^\d+_"#, options: .regularExpression) { last.removeSubrange(r) }
        return last.replacingOccurrences(of: "_", with: " ").capitalized
    }

    // The decoder converts snake_case first, so person_id arrives as personId.
    private enum K: String, CodingKey { case id, t, at, who, personId, action, target, outcome, detail, source, ref }
    /// Lenient: id may be a number or a string, and the time may be epoch seconds or ISO text.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: K.self)
        if let s = try? c.decode(String.self, forKey: .id) { id = s }
        else if let n = try? c.decode(Int.self, forKey: .id) { id = String(n) }
        else { id = UUID().uuidString }
        if let n = try? c.decode(Double.self, forKey: .t) { t = n }
        else if let s = (try? c.decode(String.self, forKey: .t)) ?? (try? c.decode(String.self, forKey: .at)), let d = ISO.parse(s) { t = d.timeIntervalSince1970 }
        else { t = 0 }
        who = try? c.decode(String.self, forKey: .who)
        personId = try? c.decode(String.self, forKey: .personId)
        ref = try? c.decode(String.self, forKey: .ref)
        action = try? c.decode(String.self, forKey: .action)
        target = try? c.decode(String.self, forKey: .target)
        outcome = try? c.decode(String.self, forKey: .outcome)
        detail = try? c.decode(String.self, forKey: .detail)
        source = try? c.decode(String.self, forKey: .source)
    }
    func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: K.self)
        try c.encode(id, forKey: .id); try c.encode(t, forKey: .t)
        try c.encodeIfPresent(who, forKey: .who); try c.encodeIfPresent(action, forKey: .action)
        try c.encodeIfPresent(target, forKey: .target); try c.encodeIfPresent(outcome, forKey: .outcome)
        try c.encodeIfPresent(detail, forKey: .detail); try c.encodeIfPresent(source, forKey: .source)
        try c.encodeIfPresent(personId, forKey: .personId); try c.encodeIfPresent(ref, forKey: .ref)
    }
}
struct ActivityList: Codable {
    var items: [ActivityEntry]
    var nextBefore: JSONValue?
    var before: String? { nextBefore?.string }
}

struct EnrolledDevice: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var model: String?
    var status: String
    var lastSeen: String?
    /// A Simulator that joined with a test key (hub web page, Test simulators).
    var test: Bool?
}
struct PeopleList: Codable {
    var people: [PersonEntry]
    var unassigned: [EnrolledDevice]?
    struct PersonEntry: Codable, Hashable, Identifiable {
        var id: String; var name: String; var role: Role?; var color: String?; var devices: [EnrolledDevice]?
        var person: Person { Person(id: id, name: name, role: role, color: color) }
    }
}

/// `POST /v1/devices/join`: a one-time code that adds a device for this person from anywhere (10 minutes).
struct JoinCode: Codable, Hashable {
    var code: String
    var expiresAt: String?
    var hub: String
    var qr: String
    /// Hub page that downloads the Android app and then joins (hub 2026-11-18+); nil on an older hub.
    var downloadUrl: String?
    var person: JoinPerson
    struct JoinPerson: Codable, Hashable { var id: String; var name: String }
}

struct CameraPass: Codable { var playerUrl: String; var hlsUrl: String?; var expiresAt: String? }
/// One Frigate detection (person, car, package...).
struct CameraEvent: Codable, Hashable, Identifiable {
    var id: String
    var label: String
    var start: String
    var end: String?
    var camera: String?
    var cameraName: String?
    var subLabel: String?
    var score: Double?
    var zones: [String]?
    var thumbUrl: String?
    var snapshotUrl: String?
    var clipUrl: String?
    /// What happened in plain words ("A package was left at the front door"); search answers carry it.
    var line: String?

    var date: Date { ISO.parse(start) ?? .distantPast }
    var title: String { (subLabel?.isEmpty == false ? subLabel! : label).capitalized }
    /// person, car, package or animal: the hub's kinds (hub/camerasense.py KIND_LABELS).
    static func kind(of label: String) -> String {
        switch label.lowercased() {
        case "car", "truck", "motorcycle", "bus", "bicycle": "car"
        case "dog", "cat", "deer", "bear", "horse", "fox", "raccoon", "bird", "squirrel", "rabbit", "skunk": "animal"
        default: label.lowercased()
        }
    }
    var symbol: String {
        switch label.lowercased() {
        case "person", "face": "figure.walk"
        case "car", "truck", "motorcycle", "bus": "car.fill"
        case "bicycle": "bicycle"
        case "dog": "dog.fill"
        case "cat": "cat.fill"
        case "bird": "bird.fill"
        case "deer", "bear", "horse", "animal": "pawprint.fill"
        case "package": "shippingbox.fill"
        default: "video.fill"
        }
    }
}
struct CameraEvents: Codable {
    var items: [CameraEvent]
    /// The hub may send this as text or a number.
    var nextBeforeValue: JSONValue?
    var nextBefore: String? {
        guard let v = nextBeforeValue else { return nil }
        if let s = v.string { return s }
        if let d = v.double { return d == d.rounded() ? String(Int(d)) : String(d) }
        return nil
    }
    private enum CodingKeys: String, CodingKey { case items, nextBeforeValue = "nextBefore" }
}
struct CameraList: Codable { var cameras: [Camera] }

/// GET /v1/cameras/search?q=: a question in plain words, a one-line answer and the events behind it.
struct CameraSearch: Codable {
    var answer: String
    var items: [CameraEvent]
    var by: String?
    var count: Int?
}

/// GET /v1/cameras/days: each day Frigate still keeps events for, newest first.
struct CameraDays: Codable {
    var days: [Day]
    struct Day: Codable, Hashable, Identifiable {
        var day: String
        var count: Int
        var kinds: [String: Int]?
        var cameras: [String: Int]?
        var id: String { day }
        /// Local midnight of that day.
        var date: Date? {
            let f = DateFormatter(); f.calendar = Calendar(identifier: .gregorian); f.dateFormat = "yyyy-MM-dd"
            f.timeZone = .current
            return f.date(from: day)
        }
    }
}

/// GET /v1/cameras/{id}/recordings: the days and hours Frigate keeps video for, newest first.
struct CameraRecordings: Codable {
    var camera: String
    var days: [Day]
    struct Day: Codable, Hashable, Identifiable {
        var day: String
        var hours: [Hour]
        var id: String { day }
    }
    struct Hour: Codable, Hashable { var hour: Int; var minutes: Int; var events: Int? }
}

/// GET /v1/cameras/overnight: what the cameras saw last night, in two or three sentences.
struct CameraOvernight: Codable {
    var day: String
    var summary: String?
    var by: String?
    var ready: Bool?
    var counts: [String: Int]?
    var visits: [Visit]?
    struct Visit: Codable, Hashable, Identifiable {
        var time: String?
        var camera: String
        var kind: String
        var text: String
        var times: Int?
        var eventId: String?
        var thumbUrl: String?
        var id: String { eventId ?? "\(camera)|\(time ?? "")" }
        var date: Date { time.flatMap { ISO.parse($0) } ?? .distantPast }
    }
}
struct StreamInfo: Codable { var hlsUrl: String; var expiresAt: String? }

/// Requests (Overseerr), active downloads, what was recently added, what's coming up, and anything broken.
struct Pipeline: Codable, Hashable {
    var requests: [Request]?
    var downloads: [Download]?
    var recent: [Item]?
    var upcoming: [Item]?
    var failures: [Failure]?
    struct Request: Codable, Hashable {
        var kind: String?; var title: String; var year: Int?; var posterUrl: String?
        var status: String?; var mediaStatus: String?; var requestedBy: String?; var requestedAt: String?
        var stableID: String { title + (requestedAt ?? "") }
    }
    struct Download: Codable, Hashable, Identifiable {
        var title: String; var progress: Double?; var etaS: Double?; var state: String?; var source: String?; var error: String?
        var id: String { title }
    }
    struct Item: Codable, Hashable, Identifiable {
        var kind: String?; var title: String; var detail: String?; var at: String?; var source: String?; var hasFile: Bool?
        var id: String { title + (detail ?? "") + (at ?? "") }
        var date: Date? { at.flatMap(ISO.parse) }
    }
    struct Failure: Codable, Hashable, Identifiable {
        var source: String?; var error: String?; var title: String?; var detail: String?
        var id: String { (source ?? "") + (error ?? title ?? "") }
    }
}

struct LanguageFix: Codable { var ok: Bool?; var message: String; var audio: String?; var subtitles: String?; var switchedNow: Bool? }
struct ActionReply: Codable {
    var ok: Bool?; var message: String?; var dryRun: Bool?; var job: Int?; var commandId: String?
    /// The hub took it and answers at once; how it finished arrives as device events (or an action_result).
    var accepted: Bool?; var requestId: String?
}

/// One SSE message from /v1/events.
struct HubEvent: Decodable {
    var type: String
    var data: JSONValue?
}

enum ISO {
    static func parse(_ s: String) -> Date? {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let d = f.date(from: s) { return d }
        f.formatOptions = [.withInternetDateTime]
        if let d = f.date(from: s) { return d }
        // Floating local time with no zone ("2026-11-12T16:00:00"), as the calendar export sends.
        let local = DateFormatter()
        local.locale = Locale(identifier: "en_US_POSIX"); local.timeZone = .current
        for fmt in ["yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd'T'HH:mm"] {
            local.dateFormat = fmt
            if let d = local.date(from: s) { return d }
        }
        f.formatOptions = [.withFullDate]
        f.timeZone = .current
        return f.date(from: s)
    }
    /// Python's microseconds ("…:50.003882+00:00") cut to milliseconds, which ISO8601DateFormatter reads.
    static func millis(_ s: String) -> String {
        guard let dot = s.firstIndex(of: ".") else { return s }
        let start = s.index(after: dot)
        let end = s[start...].firstIndex { !$0.isNumber } ?? s.endIndex
        let digits = s[start..<end]
        guard digits.count > 3 else { return s }
        return String(s[..<s.index(after: dot)]) + digits.prefix(3) + s[end...]
    }
    /// "2026-11-14" in local time.
    static func day(_ d: Date) -> String {
        let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.timeZone = .current; f.dateFormat = "yyyy-MM-dd"
        return f.string(from: d)
    }
    static func parseDay(_ s: String) -> Date? {
        let f = DateFormatter(); f.locale = Locale(identifier: "en_US_POSIX"); f.timeZone = .current; f.dateFormat = "yyyy-MM-dd"
        return f.date(from: String(s.prefix(10)))
    }
}

extension Me {
    /// A phone still waiting for approval has no person yet, and the hub sends `"person": null`.
    /// Decode that as a placeholder so the app shows the waiting screen instead of hanging on launch.
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        person = try c.decodeIfPresent(Person.self, forKey: .person) ?? Person(id: "", name: "")
        role = try c.decode(Role.self, forKey: .role)
        capabilities = try c.decodeIfPresent([String].self, forKey: .capabilities) ?? []
        device = try c.decodeIfPresent(DeviceInfo.self, forKey: .device)
        remoteUrl = try c.decodeIfPresent(String.self, forKey: .remoteUrl)
        atHome = try c.decodeIfPresent(Bool.self, forKey: .atHome)
        dryRun = try c.decodeIfPresent(Bool.self, forKey: .dryRun)
        child = try c.decodeIfPresent(ChildInfo.self, forKey: .child)
        guest = try c.decodeIfPresent(GuestInfo.self, forKey: .guest)
        settingsVersion = try c.decodeIfPresent(Int.self, forKey: .settingsVersion)
        preview = try c.decodeIfPresent(PreviewInfo.self, forKey: .preview)
    }
}

// The hub sends `year` as text ("2024") and can leave `title` null when a lookup fails;
// decode both leniently so one odd row doesn't blank the whole pipeline.
extension Pipeline.Request {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = try c.decodeIfPresent(String.self, forKey: .kind)
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "Untitled"
        year = (try? c.decodeIfPresent(Int.self, forKey: .year))
            ?? (try? c.decodeIfPresent(String.self, forKey: .year)).flatMap { $0.flatMap { Int($0) } }
        posterUrl = try? c.decodeIfPresent(String.self, forKey: .posterUrl)
        status = try? c.decodeIfPresent(String.self, forKey: .status)
        mediaStatus = try? c.decodeIfPresent(String.self, forKey: .mediaStatus)
        requestedBy = try? c.decodeIfPresent(String.self, forKey: .requestedBy)
        requestedAt = try? c.decodeIfPresent(String.self, forKey: .requestedAt)
    }
}

extension Pipeline.Download {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "Untitled"
        progress = try? c.decodeIfPresent(Double.self, forKey: .progress)
        etaS = try? c.decodeIfPresent(Double.self, forKey: .etaS)
        state = try? c.decodeIfPresent(String.self, forKey: .state)
        source = try? c.decodeIfPresent(String.self, forKey: .source)
        error = try? c.decodeIfPresent(String.self, forKey: .error)
    }
}

extension Pipeline.Item {
    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = try? c.decodeIfPresent(String.self, forKey: .kind)
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "Untitled"
        detail = try? c.decodeIfPresent(String.self, forKey: .detail)
        at = try? c.decodeIfPresent(String.self, forKey: .at)
        source = try? c.decodeIfPresent(String.self, forKey: .source)
        hasFile = try? c.decodeIfPresent(Bool.self, forKey: .hasFile)
    }
}

// MARK: - Ask on every screen (GET /v1/assistant/suggest)

/// What the hub offers in the Ask panel for the screen the person is on. `ready` is false when the AI is off
/// or out of budget: then only `do` and `open` chips come, and they work without it.
struct AskSuggestions: Decodable, Hashable {
    var ready: Bool
    var about: String?
    var chips: [AskChip]
}

struct AskChip: Decodable, Hashable, Identifiable {
    var kind: String            // "ask" (a question for Ask), "do" (one hub request), "open" (a thomascreek:// link)
    var text: String
    var url: String?
    var request: AskChipRequest?
    var id: String { kind + "|" + text }
}

/// Sent by the app like a button press: Face ID or a confirm when the hub asks for one.
struct AskChipRequest: Decodable, Hashable {
    var method: String
    var path: String
    var summary: String
    var body: JSONValue?
}

// MARK: - Search (GET /v1/search)

struct SearchResults: Decodable, Hashable {
    var query: String
    var groups: [SearchGroup]
    var top: SearchItem?
    var command: SearchCommand?
    var pending: [String]?
    var ask: Bool?
}

struct SearchGroup: Decodable, Hashable, Identifiable {
    var type: String
    var title: String
    var total: Int?
    var items: [SearchItem]
    var id: String { type }
}

struct SearchItem: Decodable, Hashable, Identifiable {
    var id: String
    var type: String
    var title: String
    var subtitle: String?
    var score: Double?
    var source: String?
    var ref: String?
    var deepLink: String?
    var action: SearchAction?
    var verb: String?
    var imageUrl: String?
    var symbol: String?
    var roomId: String?
    var kind: String?
    var media: MediaItem?
    var request: MediaAsk?
    var chore: ChoreRef?

    struct MediaAsk: Decodable, Hashable { var mediaId: String; var title: String }
    struct ChoreRef: Decodable, Hashable { var id: JSONValue; var person: String; var done: Bool }
}

/// An action POST /v1/actions accepts as-is. "batch" runs each of `steps` in turn.
struct SearchAction: Decodable, Hashable {
    var action: String
    var target: String?
    var params: [String: JSONValue]?
    var tier: String?
    var label: String?
    var toggle: Bool?
    var on: Bool?
    var steps: [SearchAction]?

    /// Parameters as the hub wants them (keys back in snake_case).
    var body: [String: Any] {
        var out: [String: Any] = [:]
        for (k, v) in params ?? [:] { out[DeviceItem.snake(k)] = v.any }
        return out
    }
    var secure: Bool { tier == "secure" || tier == "admin" }
}

struct SearchCommand: Decodable, Hashable {
    var title: String
    var subtitle: String?
    var deepLink: String?
    var action: SearchAction?
}

extension JSONValue {
    /// Back to Foundation types, for a request body.
    var any: Any {
        switch self {
        case .string(let s): s
        case .number(let n): n == n.rounded() && abs(n) < 1e15 ? Int(n) as Any : n
        case .bool(let b): b
        case .object(let o): o.mapValues { $0.any }
        case .array(let a): a.map { $0.any }
        case .null: NSNull()
        }
    }
}

// MARK: - Workshop (3D printers)

struct PrinterJob: Codable, Hashable {
    var name: String
    var progress: Int?
    var minutesLeft: Int?
    var finishAt: Double?
    var layer: Int?
    var layers: Int?
    var stage: String?
}

/// The short version in /v1/home, for the House tile and the Home card.
struct PrinterSummary: Codable, Hashable, Identifiable {
    var id: String
    var name: String
    var model: String?
    var state: String
    var online: Bool?
    var setUp: Bool?
    var job: PrinterJob?
    var color: String?
}

// MARK: - Kids' ratings

/// `GET /v1/kids/ratings`: each child's rating level, which a grown-up changes with
/// `PUT /v1/people/{id}/ratings` (the answer is one `Kid`). The hub filters every row, search and play by it.
struct KidRatings: Codable, Hashable {
    var kids: [Kid]
    var levels: [Level]?
    var canChange: Bool?

    struct Kid: Codable, Hashable, Identifiable {
        var person: String
        var name: String?
        var level: String
        var ratings: [String]?
        var id: String { person }
    }

    struct Level: Codable, Hashable, Identifiable {
        var id: String
        var label: String
    }
}

// MARK: - Christmas tree

/// `GET /v1/tree` and the answer to every change under `/v1/tree/*`: the tree's WLED controller now, each strand
/// (output), and the menu the hub picked (quick buttons, vibes, colors, effects, palettes, saved presets).
struct TreeLights: Codable, Hashable {
    var name: String
    var online: Bool?
    var on: Bool
    var brightness: Int?
    var summary: String?
    var vibe: String?
    var live: Bool?
    var note: String?
    var outputs: [Output]
    var quick: [Item]
    var vibes: [Vibe]
    var colors: [Swatch]
    var effects: [Effect]
    var palettes: [Item]
    var presets: [Preset]
    var canSave: Bool?
    /// Practice mode on the hub: nothing was changed.
    var dryRun: Bool?
    var message: String?

    struct Output: Codable, Hashable, Identifiable {
        var id: String
        var name: String
        var leds: Int?
        var on: Bool
        var brightness: Int?
        var effect: String?
        var effectName: String?
        var palette: String?
        var paletteName: String?
        var colors: [String]?
        var speed: Int?
        var size: Int?
        var down: Bool?
    }

    struct Item: Codable, Hashable, Identifiable {
        var id: String
        var name: String
        var symbol: String?
    }

    struct Vibe: Codable, Hashable, Identifiable {
        var id: String
        var name: String
        var symbol: String?
        var detail: String?
        var swatch: [String]?
    }

    struct Swatch: Codable, Hashable, Identifiable {
        var id: String
        var name: String
        var hex: String?
    }

    struct Effect: Codable, Hashable, Identifiable {
        var id: String
        var name: String
        var group: String?
        /// Runs bottom to top, so it can be turned to fall from the top instead.
        var climbs: Bool?
    }

    struct Preset: Codable, Hashable, Identifiable {
        var id: Int
        var name: String
    }
}

/// GET /v1/dinner: what "Dinner's ready" would do right now, and the call in progress (grown-ups only).
/// POST /v1/dinner {text?} rings it; POST /v1/dinner/over starts again what it paused.
struct DinnerCall: Codable, Hashable {
    var phrases: [Phrase]
    var tvs: [Screen]
    var players: [Screen]
    var speakers: Int
    var rooms: [String]
    var lights: [String]
    var summary: String
    var active: Active?
    var live: Bool?

    struct Phrase: Codable, Hashable, Identifiable { var id: String; var emoji: String; var text: String }
    struct Screen: Codable, Hashable { var name: String; var title: String? }
    struct Active: Codable, Hashable {
        var at: String?
        var by: String?
        var text: String?
        var tvs: [String]
        var players: [String]
        var dryRun: Bool?
    }
}

/// The answer to ringing dinner or finishing it.
struct DinnerReply: Codable, Hashable {
    var ok: Bool
    var dryRun: Bool?
    var message: String
    var resumed: [String]?
}
// MARK: - Taste profile

/// `GET /v1/me/taste` (or `/v1/people/{id}/taste` for a parent looking at a child), and the answer to every
/// change under it: what the hub learned this person likes to watch, and what they told it. The hub orders the
/// TVs' rows and picks the hero with it; the phone only shows it and sends the person's choices back.
struct TasteProfile: Codable, Hashable {
    var person: Person
    var paused: Bool
    var learning: Bool
    var summary: String
    var curatedBy: String?
    var genres: [Genre]
    var more: [Choice]
    var less: [Choice]
    var filmsShare: Int?
    var when: String?
    var whenLabel: String?
    var channels: [Channel]?
    var titles: [Title]
    var hidden: [Hidden]
    var choices: [String]?

    struct Person: Codable, Hashable {
        var id: String
        var name: String?
        var role: String?
    }

    struct Genre: Codable, Hashable, Identifiable {
        var genre: String
        var label: String
        var share: Int
        var id: String { genre }
    }

    struct Choice: Codable, Hashable, Identifiable {
        var genre: String
        var label: String
        var id: String { genre }
    }

    struct Channel: Codable, Hashable, Identifiable {
        var key: String
        var title: String
        var plays: Int
        var id: String { key }
    }

    struct Title: Codable, Hashable, Identifiable {
        var key: String
        var kind: String
        var title: String
        var plays: Int
        var genres: [String]?
        var id: String { key }
    }

    struct Hidden: Codable, Hashable, Identifiable {
        var key: String
        var title: String
        var id: String { key }
    }
}

/// The hub's AI page (`GET /v1/ai`, admins): this month's spend on every AI feature, the monthly limit that stops
/// all of it, a limit suggested from real use, and each feature with its switch.
struct AISummary: Codable, Hashable {
    var month: String
    var spendUsd: Double
    var capUsd: Double?
    var leftUsd: Double?
    /// no_cap, on, warn (80 % used) or capped
    var status: String
    var ready: Bool?
    var suggested: Suggested
    var features: [Feature]

    struct Suggested: Codable, Hashable {
        var usd: Double
        var why: String
    }

    struct Feature: Codable, Hashable, Identifiable {
        var id: String
        var title: String
        var about: String
        var area: String?
        var areaTitle: String?
        var on: Bool
        var costUsd: Double
        var runs: Int
        var lastRun: Double?
        /// A house-brain job: it is switched in the Jobs list too.
        var brainJob: Bool?
        /// Spend under a name nobody registered: counted toward the limit, no switch.
        var unregistered: Bool?
    }
}

// MARK: - House upkeep (GET /v1/upkeep, hub/selffix.py)

/// GET /v1/house-guide: every page and photo of the house guide by its hash (hub/houseguide.py). The phone keeps a
/// copy of each, so the guide opens with no internet.
struct HouseGuideList: Codable, Hashable {
    var title: String
    var version: String
    var bytes: Int
    var canEdit: Bool?
    var files: [File]
    struct File: Codable, Hashable { var path: String; var sha: String; var bytes: Int }
}

/// GET /v1/house-rooms: the dollhouse rooms this house keeps on its hub (hub/houserooms.py), each with its files by
/// hash. A room is a row of the app's own Rooms/catalog.json; its files are named the same way.
struct HouseRoomList: Codable, Hashable {
    var version: String
    var rooms: [Room]
    struct Room: Codable, Hashable {
        var id: String; var title: String; var symbol: String
        var model: String; var devices: String; var mapping: String; var appearance: String; var life: String?
        var views: DollhouseViews?
        var files: [File]
    }
    struct File: Codable, Hashable { var path: String; var sha: String; var bytes: Int }
}

/// A camera of the dollhouse, in the model's metres.
struct DollhouseShotSpec: Codable, Hashable {
    var position: [Double]
    var target: [Double]
    var fov: Double
}

struct DollhouseViews: Codable, Hashable {
    var dollhouse: DollhouseShotSpec
    var close: DollhouseShotSpec
    var top: DollhouseShotSpec
}

/// Chores off the Home screen, what the hub is fixing now, and what it fixed by itself this week. Admins only.
/// GET /v1/places: one line per room, best first (hub/places.py). `tone`: warn (open or unlocked), on, off.
struct PlacesBody: Codable, Hashable {
    var rooms: [PlaceRoom]
    var floors: [PlaceFloor]?
    struct PlaceRoom: Codable, Hashable, Identifiable {
        var id: String; var name: String; var floorId: String?; var line: String; var rank: Int; var tone: String?
    }
    struct PlaceFloor: Codable, Hashable, Identifiable { var id: String; var name: String }
}

struct UpkeepBody: Codable, Hashable {
    var jobs: [UpkeepJob]
    /// One summary line per source, shown over its group ("Storage is fine until May."). Newer hubs only.
    var notes: [UpkeepNote]?
    var fixing: [UpkeepFixing]
    var fixed: [FixRecord]
    var fixedByItself: Int
    var nextReminder: String?
    var summary: String
}

struct UpkeepJob: Codable, Hashable, Identifiable {
    var key: String
    var kind: String
    /// "Hub", or the name another part of the hub gave its chores ("Smart home devices").
    var group: String
    /// warn or bad
    var level: String
    var title: String
    var why: String
    var short: String?
    /// Where the iPhone opens it (thomascreek://…).
    var ref: String?
    var link: String?
    /// "Why is this broken?" on the hub web page, when it has one.
    var whyRef: String?
    var id: String { key }
}

struct UpkeepNote: Codable, Hashable {
    var group: String
    var text: String
}

struct UpkeepFixing: Codable, Hashable, Identifiable {
    var key: String
    var title: String
    var label: String
    var since: Double
    var id: String { key }
}

/// One row of the hub's fix log: something it (or an admin) fixed or tried.
struct FixRecord: Codable, Hashable, Identifiable {
    var id: String
    var at: Double
    var key: String
    /// house or media
    var area: String
    var action: String
    var label: String
    /// hub (by itself) or admin
    var by: String
    var ok: Bool
    var words: String
    var title: String
    var date: Date { Date(timeIntervalSince1970: at) }
}

// MARK: - Network activity

/// `GET /v1/network/activity` and `/v1/network/activity/summary` (hub/netsense.py): what the kids' devices did on
/// the home network, summed by the hub from the Firewalla's flows, for all the kids or one child. Kids only: the hub
/// never sends a grown-up's, shared or unassigned device. The hub decides what stands out and writes the summary.
struct NetworkActivity: Codable, Hashable {
    var period: String
    var since: Double?
    var until: Double?
    var readAt: Double?
    var scope: Scope
    var totals: Totals
    var categories: [Category]
    var devices: [Device]
    var sites: [Site]
    var flags: [Flag]
    var partial: Bool?
    var views: [ViewOption]?
    var summary: Summary?
    var knownKidDevices: Int?

    struct Scope: Codable, Hashable {
        var kind: String
        var id: String
        var title: String
    }

    struct Totals: Codable, Hashable {
        var total: Double
        var down: Double
        var up: Double
        var size: String
        var devices: Int
        var blocked: Int?
        var inboundBlocked: Int?
    }

    struct Category: Codable, Hashable, Identifiable {
        var id: String
        var label: String
        var size: String
        var share: Double
    }

    struct Device: Codable, Hashable, Identifiable {
        var id: String
        var name: String
        var type: String?
        var owner: String?
        var ownerId: String?
        var total: Double
        var up: Double
        var down: Double
        var size: String
        var categories: [Category]?
        var sites: [Site]?
        var blocked: Int?

        struct Category: Codable, Hashable, Identifiable {
            var id: String
            var label: String
            var size: String
        }
    }

    struct Site: Codable, Hashable, Identifiable {
        var domain: String
        var size: String
        var id: String { domain }
    }

    struct Flag: Codable, Hashable, Identifiable {
        var level: String       // bad | warn | note
        var kind: String
        var text: String
        var device: String?
        var id: String { "\(kind):\(device ?? ""):\(text)" }
    }

    struct ViewOption: Codable, Hashable, Identifiable {
        var id: String
        var title: String
    }

    struct Summary: Codable, Hashable {
        var headline: String
        var text: String
        var points: [String]
        var by: String          // ai | rules
        var note: String?
    }
}

/// `POST /v1/network/ask`: a question about the network, answered in plain words.
struct NetworkAnswer: Codable, Hashable {
    var answer: String
    var by: String
}
// MARK: - What the house learned from use

/// `GET /v1/me/use` (or `/v1/people/{id}/use` for a parent looking at a child), and the answer to every change
/// under it (hub/uselog.py): what this person uses most, what keeps showing and is never opened (it sinks), and
/// the hub's "You never open X. Quiet it?" offers. The hub learns and decides; the phone shows it and answers.
struct UseProfile: Codable, Hashable {
    var paused: Bool
    var learned: [Learned]
    var sinking: [Sinking]
    var quieted: [Quieted]
    var offers: [Offer]

    struct Learned: Codable, Hashable, Identifiable {
        var useKey: String
        var kind: String
        var label: String
        var weight: Double
        var lastUsed: Double?
        var id: String { useKey }
    }

    struct Sinking: Codable, Hashable, Identifiable {
        var useKey: String
        var kind: String
        var label: String
        var why: String
        var id: String { useKey }
    }

    struct Quieted: Codable, Hashable, Identifiable {
        var useKey: String
        var at: Double?
        var id: String { useKey }
    }

    struct Offer: Codable, Hashable, Identifiable {
        var useKey: String
        var kind: String
        var label: String
        var why: String
        var ask: String
        var id: String { useKey }
    }
}

/// A browser waiting to be signed in to the hub's web page (GET /v1/admin/web-signin), shown before Face ID.
struct WebSignIn: Codable, Hashable {
    /// "Chrome on Mac", in the hub's own words.
    var browser: String
    /// The household's name for that device, when the hub knows it.
    var device: String?
    var address: String?
    /// The page is open on this very phone.
    var sameDevice: Bool
    var askedS: Int
    var expiresIn: Int
}
