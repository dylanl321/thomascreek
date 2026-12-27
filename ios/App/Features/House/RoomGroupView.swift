import SwiftUI

/// Several rooms as one tile on House (the basement). The hub says which (`HomeSnapshot.groups`).
struct RoomGroupTile: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    let group: RoomGroup

    var body: some View {
        let n = (store.home?.rooms(in: group) ?? []).reduce(0) { $0 + store.lightsOn(in: $1) }
        StateTile(symbol: group.symbol ?? "stairs", title: group.name,
                  detail: group.summary ?? (n > 0 ? "\(n) light\(n == 1 ? "" : "s") on" : "Lights off"), on: n > 0) {
            router.go(.roomGroup(group.id))
        }
    }
}

/// The whole basement on one page: its 3D views, one switch for all its lights, then each room's controls.
struct RoomGroupView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    let groupID: String

    private let grid = [GridItem(.adaptive(minimum: 150), spacing: 10)]

    var body: some View {
        let group = store.home?.group(groupID)
        let rooms = group.map { store.home?.rooms(in: $0) ?? [] } ?? []
        let models = group.map { DollhouseCatalog.rooms(in: $0, store.home) } ?? []
        let lights = rooms.flatMap { store.home?.devices(in: $0) ?? [] }.filter { $0.kind == .light }
        let bare = rooms.filter { controls(in: $0).isEmpty }
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                if !models.isEmpty {
                    SectionHeader("In 3D", live: true)
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 10) { ForEach(models) { DollhouseTile(room: $0, within: group?.name) } }
                    }
                }
                if !lights.isEmpty { allLights(lights) }
                ForEach(rooms) { room in
                    let devices = controls(in: room)
                    if !devices.isEmpty {
                        SectionHeader(title: room.name, live: true) {
                            Button("Open") { router.go(.room(room.id)) }
                                .font(.subheadline.weight(.medium))
                                .accessibilityLabel("Open \(room.name)")
                        }
                        LazyVGrid(columns: grid, spacing: 10) { ForEach(devices) { DeviceTile(device: $0, places: [room.name, group?.name ?? ""]) } }
                    }
                }
                if !bare.isEmpty {
                    SectionHeader("Other rooms")
                    LazyVGrid(columns: grid, spacing: 10) { ForEach(bare) { RoomTile(room: $0) } }
                }
                if store.home == nil { LoadingCard() }
                else if rooms.isEmpty { EmptyCard(symbol: "stairs", title: "These rooms aren't grouped any more", detail: "Each room is on House.") }
            }
            .screen()
        }
        .background(Backdrop())
        .navigationTitle(group?.name ?? "Rooms")
        .refreshable { await store.loadHome(); await DollhouseStore.shared.sync() }
    }

    private func allLights(_ lights: [DeviceItem]) -> some View {
        let on = lights.filter(\.isOn).count
        return HStack {
            Label(on == 0 ? "Lights off" : "\(on) light\(on == 1 ? "" : "s") on", systemImage: on == 0 ? "lightbulb" : "lightbulb.fill")
                .font(.headline)
            Spacer()
            Button(on > 0 ? "All off" : "All on") {
                store.performBatch("light.set", items: lights.map { l in
                    (target: l.id, params: ["on": on == 0] as [String: Any],
                     optimistic: { (d: inout DeviceItem) in d.state["on"] = .bool(on == 0) })
                })
            }
            .buttonStyle(.bordered)
        }
        .card()
    }

    /// What a room's own page shows, lights first. Cameras and settings stay on their own screens.
    private func controls(in room: Room) -> [DeviceItem] {
        let all = (store.home?.devices(in: room) ?? []).filter { d in
            if d.kind == .climate { return d.available != false && d["available"]?.bool != false }
            return ![.camera, .select].contains(d.kind)
        }
        return all.filter { $0.kind == .light } + all.filter { $0.kind != .light }
    }
}
