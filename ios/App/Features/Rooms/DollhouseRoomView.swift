import SwiftUI
import UIKit

/// The living room, and any later room dropped into `Rooms/catalog.json`.
/// The hero is the model. The sections under it are the same devices. Advanced opens the existing room screen.
struct DollhouseRoomView: View {
    let roomID: String

    var body: some View {
        if let room = DollhouseCatalog.room(roomID) {
            DollhouseRoomPage(room: room).id(room.id)   // a new room from a deep link gets its own scene
        } else {
            ContentUnavailableView("This room doesn't have a model yet", systemImage: "cube.transparent",
                                    description: Text("Rooms the hub has a model of show here once this phone has fetched them."))
                .task { await DollhouseStore.shared.sync() }
        }
    }
}

private struct DollhouseRoomPage: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let room: DollhouseRoom
    @State private var controller: DollhouseController
    @State private var loaded = false
    @State private var failure: String?
    @State private var highlighted: String?
    @State private var visible = false
    @State private var detail: DollhouseDetail?
    @State private var site: DollhouseSite?

    init(room: DollhouseRoom) {
        self.room = room
        _controller = State(initialValue: DollhouseController(room: room))
    }

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    hero(proxy)
                    if !room.devices.devices.isEmpty {
                        presets
                    }
                    ForEach(room.devices.devices) { device in
                        DollhouseDeviceCard(room: room, device: device, on: isOn(device.name), highlighted: highlighted == device.name,
                                            set: { set(device, $0) }, choose: { setOption(device, $0) })
                            .id(device.name)
                    }
                    if let extras = room.mapping.also, !extras.isEmpty {
                        SectionHeader("Also in this room")
                        ForEach(extras) { extra in
                            AlsoInRoomCard(extra: extra)
                        }
                    }
                    if room.isProperty {
                        roomLinks
                    } else {
                        if climate != nil || !room.fromHub { SectionHeader("Climate", live: climate != nil) }
                        if let climate {
                            ClimateCard(device: climate)
                        } else if !room.fromHub {
                            NotSetUpCard(symbol: "thermometer.medium", title: "Climate",
                                         note: "Set climate_entity_id in this room's hub-mapping.json.")
                        }
                        if inHub { advanced }
                    }
                }
                .screen()
            }
        }
        .background(Backdrop())
        .sheet(item: $detail) { item in
            if let device = room.device(item.name) {
                ScrollView {
                    DollhouseDeviceCard(room: room, device: device, on: isOn(device.name), highlighted: false,
                                        set: { set(device, $0) }, choose: { setOption(device, $0) })
                        .padding()
                }
                .presentationDetents([.height(300), .medium])
                .presentationDragIndicator(.visible)
                .presentationBackground(.ultraThinMaterial)
            }
        }
        .navigationTitle(room.title)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarLeading) { LivePill() }
            if !room.isProperty, inHub {
                ToolbarItem(placement: .primaryAction) {
                    Button("Advanced") { router.go(.room(room.mapping.roomId)) }
                }
            }
        }
        .task {
            guard !loaded else { return }
            visible = true
            // The model takes seconds to open. Only the file is read off the main thread (it was a frozen page for
            // up to 6 s); the controller adopts it here on the main thread, so the controls below are usable at once
            // and nothing else touches the controller while it loads.
            if let url = controller.modelURL() {
                let opened = await Task.detached(priority: .userInitiated) { try? DollhouseController.open(url) }.value
                guard !Task.isCancelled else { return }
                if let opened { controller.adopt(opened) } else { controller.failed() }
            }
            failure = controller.error
            loaded = true
            controller.setReduceMotion(reduceMotion)
            controller.noteWeather(sunWeather)
            controller.setLifeRunning(lifeRunning)
            DollhouseLife.festive = store.holidaySeason
            controller.startLife(real: states(), owned: ownedDevices(), sunrise: sunDate(store.home?.weather?.sunrise), sunset: sunDate(store.home?.weather?.sunset))
        }
        .onAppear {
            visible = true
            guard loaded else { return }
            controller.setLifeRunning(lifeRunning)
        }
        .onDisappear {
            visible = false
            controller.setLifeRunning(false)
        }
        .onChange(of: scenePhase) { _, _ in
            guard loaded else { return }
            controller.setLifeRunning(lifeRunning)
        }
        .onChange(of: reduceMotion) { _, reduced in
            controller.setReduceMotion(reduced)
        }
        .onChange(of: sunWeather) { _, weather in
            guard loaded else { return }
            controller.noteWeather(weather)
        }
        .onChange(of: sunKey) { _, _ in
            guard loaded else { return }
            controller.noteSun(sunrise: sunDate(store.home?.weather?.sunrise), sunset: sunDate(store.home?.weather?.sunset))
        }
        .onReceive(NotificationCenter.default.publisher(for: Notification.Name("NSProcessInfoPowerStateDidChange"))) { _ in
            guard loaded else { return }
            controller.setLifeRunning(lifeRunning)
        }
        .onChange(of: pictureKey) { _, _ in
            guard loaded else { return }
            controller.noteHub(real: states(), owned: ownedDevices())
        }
    }

    private func hero(_ proxy: ScrollViewProxy) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ZStack(alignment: .topTrailing) {
                Group {
                    if let failure {
                        ContentUnavailableView("The model didn't open", systemImage: "cube.transparent", description: Text(failure))
                    } else if loaded {
                        // A tap controls the device in place (no scrolling to its row). A long press opens its
                        // full control (brightness, options) in a sheet over the model.
                        DollhouseViewport(controller: controller, onTap: { name in
                            if let device = room.device(name), room.isConfigured(name), room.control(for: name) != .status {
                                set(device, !isOn(name))
                            } else {
                                detail = DollhouseDetail(name: name)
                            }
                            highlighted = name
                            Task {
                                try? await Task.sleep(for: .seconds(1.6))
                                if highlighted == name { highlighted = nil }
                            }
                        }, onLongPress: { name in
                            detail = DollhouseDetail(name: name)
                        }, onSite: { tapped in
                            site = tapped
                        })
                    } else {
                        ProgressView("Opening \(room.title)…")
                    }
                }
                .frame(maxWidth: .infinity)
                .frame(height: 440)
                .confirmationDialog(site?.title ?? "", isPresented: Binding(get: { site != nil }, set: { if !$0 { site = nil } }),
                                    titleVisibility: .visible, presenting: site) { tapped in
                    if tapped == .house {
                        ForEach(DollhouseCatalog.indoorRooms) { indoor in
                            Button(indoor.title) { router.go(.dollhouse(indoor.id)) }
                        }
                    }
                    Button("Cancel", role: .cancel) {}
                } message: { tapped in
                    Text(tapped == .house ? "Open a room" : "The garage apartment doesn't have a model yet.")
                }
                // No card and no mask: the cutaway sits on the app background like a dollhouse.

                Menu {
                    Button("Dollhouse", systemImage: "cube.transparent") { controller.place(.dollhouse, animated: true) }
                    Button("Closer", systemImage: "plus.magnifyingglass") { controller.place(.close, animated: true) }
                    Button("Top", systemImage: "square.split.bottomrightquarter") { controller.place(.top, animated: true) }
                } label: {
                    Image(systemName: "view.3d")
                        .font(.body.weight(.semibold))
                        .padding(10)
                        .background(.ultraThinMaterial, in: Circle())
                }
                .padding(12)
                .accessibilityLabel("Camera")
            }
            HStack {
                Freshness(date: store.home?.generated, live: true)
                Spacer()
                Text(room.isProperty ? "Tap the house for rooms · pinch to zoom · two fingers to pan" : "Tap a light · hold for more · pinch to zoom")
                    .font(.caption)
                    .foregroundStyle(Theme.dim)
            }
        }
    }

    private var presets: some View {
        VStack(alignment: .leading, spacing: 8) {
            SectionHeader("Scenes")
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    ForEach(room.presetIDs(), id: \.self) { id in
                        Button(DollhouseRoom.presetTitle(id)) { applyPreset(id) }
                            .font(.subheadline.weight(.semibold))
                            .padding(.horizontal, 14)
                            .padding(.vertical, 8)
                            .background(Theme.card, in: Capsule())
                            .overlay(Capsule().stroke(Theme.line))
                    }
                }
            }
            Text("Linked devices change in the house. Anything still unlinked changes in the model only.")
                .font(.footnote)
                .foregroundStyle(Theme.dim)
        }
    }

    /// The property page lists the rooms instead of a climate card and an Advanced screen.
    private var roomLinks: some View {
        VStack(alignment: .leading, spacing: 8) {
            SectionHeader("Rooms")
            ForEach(DollhouseCatalog.indoorRooms) { indoor in
                Button { router.go(.dollhouse(indoor.id)) } label: {
                    HStack(spacing: 12) {
                        Image(systemName: indoor.symbol).foregroundStyle(Theme.accent).frame(width: 28)
                        Text(indoor.title).font(.headline).foregroundStyle(Theme.fg)
                        Spacer()
                        Image(systemName: "chevron.right").font(.caption.weight(.semibold)).foregroundStyle(Theme.dim)
                    }
                    .card()
                }
                .buttonStyle(.plain)
            }
        }
    }

    /// A hallway or a closet has a model but no room screen: Home Assistant doesn't know it as a room.
    private var inHub: Bool { !room.mapping.roomId.hasPrefix("scan:") }

    private var advanced: some View {
        Button { router.go(.room(room.mapping.roomId)) } label: {
            HStack(spacing: 12) {
                Image(systemName: "slider.horizontal.3").foregroundStyle(Theme.accent)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Advanced").font(.headline).foregroundStyle(Theme.fg)
                    Text("Every control already on the \(room.title) screen").font(.footnote).foregroundStyle(Theme.dim)
                }
                Spacer()
                Image(systemName: "chevron.right").font(.caption.weight(.semibold)).foregroundStyle(Theme.dim)
            }
            .card()
        }
        .buttonStyle(.plain)
    }

    private var climate: DeviceItem? {
        if let id = room.mapping.climateEntityId, let device = store.home?.device(id), device.kind == .climate {
            return device
        }
        return store.home?.devices?.first {
            $0.kind == .climate && $0.roomId == room.mapping.roomId && $0.isAvailable
        }
    }

    /// Changes when a linked device or a model-only override changes, so the hero eases to the new picture.
    private var pictureKey: String {
        room.devices.devices.map { "\($0.name):\(Int((level($0.name) * 100).rounded()))" }.joined(separator: ",")
    }

    /// Motion pauses off this page, in the background, and in Low Power Mode.
    private var lifeRunning: Bool {
        visible && scenePhase == .active && !ProcessInfo.processInfo.isLowPowerModeEnabled
    }

    private var sunKey: String {
        "\(store.home?.weather?.sunrise ?? "")|\(store.home?.weather?.sunset ?? "")"
    }

    /// The house's (rounded) location and cloud cover, for the sun through the windows.
    private var sunWeather: DollhouseSunWeather? {
        guard let w = store.home?.weather, let lat = w.lat, let lon = w.lon else { return nil }
        return DollhouseSunWeather(latitude: lat, longitude: lon, clouds: w.clouds, symbol: w.symbol)
    }

    private func sunDate(_ raw: String?) -> Date? { raw.flatMap(ISO.parse) }

    private func ownedDevices() -> Set<String> {
        Set(room.devices.devices.filter { room.isConfigured($0.name) }.map(\.name))
    }

    private func states() -> [String: Double] {
        Dictionary(uniqueKeysWithValues: room.devices.devices.map { ($0.name, level($0.name)) })
    }

    private func known(_ name: String) -> [DeviceItem] {
        room.entities(for: name).compactMap { entity in entity.id.flatMap { store.home?.device($0) } }
    }

    private func optionValue(_ name: String) -> String? {
        known(name).compactMap { $0["value"]?.string ?? $0["state"]?.string }.first
    }

    private func isRunning(_ name: String) -> Bool {
        for entity in room.entities(for: name) {
            guard let id = entity.id, !id.isEmpty else { continue }
            if store.home?.appliances?.first(where: { $0.id == id })?.running == true { return true }
            if let device = store.home?.device(id) {
                if device.isOn { return true }
                let raw = (device["value"]?.string ?? device["state"]?.string ?? "").lowercased()
                if ["running", "on", "washing", "drying"].contains(raw) { return true }
            }
        }
        return false
    }

    private func isOn(_ name: String) -> Bool {
        guard room.isConfigured(name) else { return false }
        switch room.control(for: name) {
        case .status: return isRunning(name)
        case .select:
            let off = room.entities(for: name).first?.offOption ?? "Off"
            guard let value = optionValue(name) else { return false }
            return value.compare(off, options: .caseInsensitive) != .orderedSame && value.lowercased() != "off"
        case .light, .switch, .media, .fan:
            return known(name).contains { $0.isOn }
        }
    }

    /// 0 is off. A light that reports brightness uses that percent. Anything else that is on is full.
    private func level(_ name: String) -> Double {
        guard isOn(name) else { return 0 }
        guard room.control(for: name) == .light else { return 1 }
        let brights = known(name).filter(\.isOn).compactMap(\.brightness)
        guard let maxB = brights.max() else { return 1 }
        return min(1, max(0, maxB / 100))
    }

    private func set(_ device: DollhouseDevice, _ on: Bool) {
        guard room.isConfigured(device.name), room.control(for: device.name) != .status else { return }
        var batch = Batch()
        for entity in room.entities(for: device.name) {
            send(entity, on: on, label: device.label, into: &batch)
        }
        flush(batch)
    }

    /// Lights, switches and fans going the same way in one request (a lamp of several bulbs, a whole preset).
    private struct Batch {
        var items: [String: [(target: String, params: [String: Any], optimistic: (inout DeviceItem) -> Void)]] = [:]
        var confirm: [String: String] = [:]
    }

    private func flush(_ batch: Batch) {
        for (action, items) in batch.items {
            store.performBatch(action, items: items, confirm: batch.confirm[action])
        }
    }

    private func setOption(_ device: DollhouseDevice, _ option: String) {
        guard let entity = room.entities(for: device.name).first, let id = entity.id, !id.isEmpty else { return }
        let off = entity.offOption ?? "Off"
        let on = option.compare(off, options: .caseInsensitive) != .orderedSame && option.lowercased() != "off"
        store.perform("select.set", target: id, params: ["option": option],
                      confirm: SecureAction.reason(for: "select.set", name: device.label), optimistic: {
            $0.state["value"] = .string(option)
            $0.state["state"] = .string(option)
            $0.state["on"] = .bool(on)
        })
    }

    private func applyPreset(_ id: String) {
        let desired = room.preset(id)
        var batch = Batch()
        for device in room.devices.devices {
            guard room.isConfigured(device.name), room.control(for: device.name) != .status else { continue }
            let amount = desired[device.name] ?? 0
            for entity in room.entities(for: device.name) {
                let brightness = entity.action == "light.set" && amount > 0 ? Int((amount * 100).rounded()) : nil
                send(entity, on: amount > 0, label: device.label, brightness: brightness, into: &batch)
            }
        }
        flush(batch)
    }

    /// Face ID is asked only for the actions the rest of the app already treats as secure.
    private func send(_ entity: MappedEntity, on: Bool, label: String, brightness: Int? = nil, into batch: inout Batch) {
        guard let id = entity.id, !id.isEmpty else { return }
        let confirm = SecureAction.reason(for: entity.action, name: label)
        if entity.action == "select.set" {
            let option = on ? (entity.onOption ?? "High") : (entity.offOption ?? "Off")
            store.perform("select.set", target: id, params: ["option": option], confirm: confirm, optimistic: {
                $0.state["value"] = .string(option)
                $0.state["state"] = .string(option)
                $0.state["on"] = .bool(on)
            })
            return
        }
        if entity.action == "media.command" {
            guard let device = store.home?.device(id) else { return }
            if device.isOn == on { return }
            let command = entity.command ?? "power"
            // Power says which way: the hub turns it on or off instead of toggling, so a repeat can't undo it.
            var params: [String: Any] = ["command": command]
            if command == "power" { params["on"] = on }
            store.perform("media.command", target: id, params: params, confirm: confirm, optimistic: {
                $0.state["on"] = .bool(on)
                $0.state["state"] = .string(on ? "on" : "off")
            })
            return
        }
        var params: [String: Any] = ["on": on]
        if let brightness { params["brightness"] = brightness }
        let optimistic: (inout DeviceItem) -> Void = {
            $0.state["on"] = .bool(on)
            if let brightness { $0.state["brightness"] = .number(Double(brightness)) }
        }
        if ["light.set", "switch.set", "fan.set"].contains(entity.action) {
            batch.items[entity.action, default: []].append((id, params, optimistic))
            if let confirm { batch.confirm[entity.action] = confirm }
            return
        }
        store.perform(entity.action, target: id, params: params, confirm: confirm, optimistic: optimistic)
    }
}

private struct DollhouseDeviceCard: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    let room: DollhouseRoom
    let device: DollhouseDevice
    let on: Bool
    let highlighted: Bool
    let set: (Bool) -> Void
    let choose: (String) -> Void
    @State private var level: Double = 100
    @State private var editing = false

    private var control: DollhouseControl { room.control(for: device.name) }
    private var entities: [MappedEntity] { room.entities(for: device.name) }
    private var configured: Bool { room.isConfigured(device.name) }
    private var known: [DeviceItem] { entities.compactMap { entity in entity.id.flatMap { store.home?.device($0) } } }
    private var lights: [DeviceItem] { known.filter { $0.kind == .light } }
    private var note: String? { room.mapping.devices[device.name]?.note ?? entities.compactMap(\.note).first }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                Image(systemName: device.symbol)
                    .font(.title3)
                    .foregroundStyle(on ? Theme.warn : Theme.dim)
                    .frame(width: 28)
                VStack(alignment: .leading, spacing: 2) {
                    Text(device.label).font(.headline)
                    Text(status).font(.footnote).foregroundStyle(configured ? Theme.dim : Theme.warn)
                }
                Spacer(minLength: 8)
                if configured, control != .status, control != .select {
                    Toggle(device.label, isOn: Binding(get: { on }, set: set))
                        .labelsHidden()
                }
            }
            if control == .select {
                selectChoices
            }
            if configured, on, control == .light, !lights.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    HStack {
                        Text("Brightness")
                        Spacer()
                        Text("\(Int(level))%").monospacedDigit().foregroundStyle(Theme.dim)
                    }
                    .font(.subheadline)
                    Slider(value: $level, in: 1...100, step: 1) { editingNow in
                        editing = editingNow
                        if !editingNow { commitBrightness() }
                    }
                }
            }
            if let media = known.first(where: { $0.kind == .media || $0.kind == .speaker }) {
                Button { router.go(media.kind == .speaker ? .music : .remote(media.id)) } label: {
                    Label(media.kind == .speaker ? "Music" : "Remote", systemImage: media.kind == .speaker ? "music.note" : "av.remote.fill")
                        .font(.subheadline.weight(.semibold))
                }
                .buttonStyle(.bordered)
            }
            if !configured, let note {
                Text(note).font(.footnote).foregroundStyle(Theme.dim)
            } else if configured, known.isEmpty, control != .status {
                Text((entities.compactMap(\.id).joined(separator: ", ")) + " isn't in the latest update from home.")
                    .font(.footnote).foregroundStyle(Theme.dim)
            }
            if store.role == .admin, configured {
                Text(entities.compactMap(\.id).joined(separator: "\n"))
                    .font(.caption2.monospaced()).foregroundStyle(Theme.dim)
            }
        }
        .card()
        .overlay(RoundedRectangle(cornerRadius: 20, style: .continuous).stroke(highlighted ? Theme.accent : .clear, lineWidth: 2))
        .onAppear { adoptBrightness() }
        .onChange(of: brightness) { _, value in
            if !editing, let value { level = value }
        }
    }

    private var selectChoices: some View {
        let choices = entities.first?.options ?? ["Off", "Dim", "High"]
        let current = known.compactMap { $0["value"]?.string ?? $0["state"]?.string }.first
        return HStack(spacing: 8) {
            ForEach(choices, id: \.self) { choice in
                Button(choice) { if configured { choose(choice) } }
                    .font(.subheadline.weight(.semibold))
                    .padding(.horizontal, 12).padding(.vertical, 7)
                    .background(current?.caseInsensitiveCompare(choice) == .orderedSame ? Theme.accent.opacity(0.18) : Theme.card2, in: Capsule())
                    .foregroundStyle(configured ? Theme.fg : Theme.dim)
                    .disabled(!configured)
            }
        }
    }

    private var status: String {
        if !configured { return "Not set up" }
        if control == .status {
            if known.isEmpty, store.home?.appliances?.contains(where: { entities.compactMap(\.id).contains($0.id) }) != true {
                return "Waiting for home"
            }
            return on ? "Running" : "Idle"
        }
        if control == .select {
            return known.compactMap { $0["value"]?.string ?? $0["state"]?.string }.first ?? "Off"
        }
        if known.isEmpty { return "Waiting for home" }
        if known.allSatisfy({ !$0.isAvailable }) { return "Not responding" }
        if !on { return "Off" }
        if let value = brightness { return "\(Int(value))%" }
        if let source = known.first?["source"]?.string, !source.isEmpty { return source }
        return "On"
    }

    private var brightness: Double? { lights.compactMap(\.brightness).max() }
    private func adoptBrightness() { level = brightness ?? 100 }

    private func commitBrightness() {
        let value = Int(level)
        let items = entities.filter { $0.action == "light.set" }.compactMap(\.id).filter { !$0.isEmpty }.map {
            (target: $0, params: ["on": true, "brightness": value] as [String: Any], optimistic: { (d: inout DeviceItem) in
                d.state["on"] = .bool(true)
                d.state["brightness"] = .number(Double(value))
            })
        }
        store.performBatch("light.set", items: items, confirm: SecureAction.reason(for: "light.set", name: device.label))
    }
}

private struct NotSetUpCard: View {
    let symbol: String
    let title: String
    let note: String
    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: symbol).font(.title3).foregroundStyle(Theme.dim).frame(width: 28)
            VStack(alignment: .leading, spacing: 2) {
                Text(title).font(.headline)
                Text("Not set up").font(.footnote).foregroundStyle(Theme.warn)
                Text(note).font(.footnote).foregroundStyle(Theme.dim)
            }
        }
        .card()
    }
}

private struct AlsoInRoomCard: View {
    @Environment(HomeStore.self) private var store
    let extra: AlsoControl

    private var device: DeviceItem? { store.home?.device(extra.id) }
    private var on: Bool { device?.isOn == true }

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: extra.action == "switch.set" ? "powerplug.fill" : "lightbulb.fill")
                .font(.title3).foregroundStyle(on ? Theme.warn : Theme.dim).frame(width: 28)
            VStack(alignment: .leading, spacing: 2) {
                Text(extra.name).font(.headline)
                Text(device == nil ? "Not in the latest update" : (on ? "On" : "Off"))
                    .font(.footnote).foregroundStyle(Theme.dim)
                if let note = extra.note { Text(note).font(.caption).foregroundStyle(Theme.dim) }
            }
            Spacer(minLength: 8)
            if device != nil {
                Toggle(extra.name, isOn: Binding(get: { on }, set: set))
                    .labelsHidden()
            }
        }
        .card()
    }

    private func set(_ on: Bool) {
        store.perform(extra.action, target: extra.id, params: ["on": on],
                      confirm: SecureAction.reason(for: extra.action, name: extra.name), optimistic: {
            $0.state["on"] = .bool(on)
        })
    }
}


private struct DollhouseDetail: Identifiable {
    let name: String
    var id: String { name }
}
