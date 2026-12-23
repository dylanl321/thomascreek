import RoomPlan
import SwiftUI
import simd

/// After the scan: every door and opening, numbered on a small plan, and where each one leads.
/// Picking another room of this scan joins the two rooms through that door on the floor plan; any
/// other name ("Basement stairs", "Garage") labels a place that isn't scanned yet.
struct DoorsView: View {
    @EnvironmentObject private var library: RoomLibrary
    let scan: ScanSummary
    let loaded: LoadedScan

    @State private var links: [DoorLink] = []
    @State private var selected: String?
    @State private var naming: ScanDoor?
    @State private var customName = ""
    @State private var saving = false
    @State private var errorText: String?

    private var doors: [ScanDoor] { DoorFinder.doors(in: loaded.rooms) }
    private var roomNames: [String] { loaded.manifest.rooms.map(\.name) }

    var body: some View {
        List {
            if doors.isEmpty {
                ContentUnavailableView("No doors found", systemImage: "door.left.hand.closed",
                                       description: Text("RoomPlan didn't find a door or opening in this scan."))
            }
            ForEach(loaded.manifest.rooms, id: \.index) { entry in
                let roomDoors = doors.filter { $0.roomIndex == entry.index }
                if !roomDoors.isEmpty, entry.index < loaded.rooms.count {
                    Section {
                        DoorPlanView(room: loaded.rooms[entry.index], doors: roomDoors, numbers: numbers, selected: selected)
                            .frame(height: 220)
                            .listRowInsets(EdgeInsets())
                        ForEach(roomDoors) { door in
                            row(door)
                        }
                    } header: {
                        Text(entry.name)
                    }
                }
            }
            if !doors.isEmpty {
                Section {
                    Text("Pick another room of this scan to join them through that door on the floor plan. "
                         + "Any other name labels a place you haven't scanned yet; it joins up when you scan it.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
            }
        }
        .navigationTitle("Doors")
        .overlay(alignment: .bottom) {
            if saving {
                ProgressView("Saving…")
                    .padding()
                    .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 12))
                    .padding()
            }
        }
        .alert("Where does it lead?", isPresented: Binding(get: { naming != nil }, set: { if !$0 { naming = nil } })) {
            TextField("Basement stairs", text: $customName)
            Button("Save") {
                if let door = naming { set(door, to: customName, room: nil, outside: false) }
            }
            Button("Cancel", role: .cancel) {}
        }
        .alert("Couldn't save", isPresented: Binding(get: { errorText != nil }, set: { if !$0 { errorText = nil } })) {
            Button("OK") {}
        } message: {
            Text(errorText ?? "")
        }
        .task { links = DoorLinksStore.load(folder: scan.folder, manifest: loaded.manifest) }
    }

    /// 1, 2, 3… across the whole scan, so a number on a plan matches its row.
    private var numbers: [String: Int] {
        Dictionary(doors.enumerated().map { ($1.id, $0 + 1) }, uniquingKeysWith: { first, _ in first })
    }

    private func row(_ door: ScanDoor) -> some View {
        let link = DoorLinksStore.current(for: door, in: links)
        return Menu {
            ForEach(Array(roomNames.enumerated()), id: \.offset) { i, name in
                if i != door.roomIndex {
                    Button(name) { set(door, to: name, room: i, outside: false) }
                }
            }
            Button("Outside") { set(door, to: "Outside", room: nil, outside: true) }
            Button("Somewhere else…") {
                customName = ""
                naming = door
            }
            if link != nil {
                Button("Clear", role: .destructive) { set(door, to: nil, room: nil, outside: false) }
            }
        } label: {
            HStack {
                Text("\(numbers[door.id] ?? 0)")
                    .font(.headline.monospacedDigit())
                    .frame(width: 28, height: 28)
                    .background(Circle().fill(selected == door.id ? Color.orange : Color.accentColor.opacity(0.15)))
                VStack(alignment: .leading, spacing: 2) {
                    Text(door.title).foregroundStyle(.primary)
                    if let link {
                        Text("Leads to \(link.leadsTo)\(link.source == .voice ? " (said)" : link.source == .marked ? " (marked)" : "")")
                            .font(.subheadline).foregroundStyle(.secondary)
                    } else {
                        Text("Tap to say where it leads").font(.subheadline).foregroundStyle(.tertiary)
                    }
                }
                Spacer()
                Image(systemName: "chevron.up.chevron.down").foregroundStyle(.tertiary)
            }
        }
    }

    private func set(_ door: ScanDoor, to name: String?, room: Int?, outside: Bool) {
        let trimmed = name?.trimmingCharacters(in: .whitespacesAndNewlines)
        let updated = DoorLinksStore.setting(links, door: door, leadsTo: trimmed, roomIndex: room, outside: outside)
        let before = links
        links = updated
        selected = door.id
        saving = true
        Task {
            do {
                try await DoorLinksStore.save(updated, scan: scan, library: library)
            } catch {
                links = before
                errorText = error.localizedDescription
            }
            saving = false
        }
    }
}

/// Top-down sketch of one room: walls in grey, doors and openings as numbered coloured gaps.
struct DoorPlanView: View {
    let room: CapturedRoom
    let doors: [ScanDoor]
    let numbers: [String: Int]
    let selected: String?

    var body: some View {
        Canvas { context, size in
            let walls = room.walls.map(segment)
            let doorSegs: [(ScanDoor, (SIMD2<Float>, SIMD2<Float>))] = doors.compactMap { door in
                let surface = (room.doors + room.openings).first { $0.identifier.uuidString == door.id }
                return surface.map { (door, segment($0)) }
            }
            let points = walls.flatMap { [$0.0, $0.1] } + doorSegs.flatMap { [$0.1.0, $0.1.1] }
            guard let minX = points.map(\.x).min(), let maxX = points.map(\.x).max(),
                  let minZ = points.map(\.y).min(), let maxZ = points.map(\.y).max() else { return }
            let pad: CGFloat = 26
            let scale = min((size.width - 2 * pad) / CGFloat(max(maxX - minX, 0.5)),
                            (size.height - 2 * pad) / CGFloat(max(maxZ - minZ, 0.5)))
            let ox = (size.width - CGFloat(maxX - minX) * scale) / 2
            let oz = (size.height - CGFloat(maxZ - minZ) * scale) / 2
            func pt(_ p: SIMD2<Float>) -> CGPoint {
                CGPoint(x: ox + CGFloat(p.x - minX) * scale, y: oz + CGFloat(p.y - minZ) * scale)
            }
            for (a, b) in walls {
                var path = Path()
                path.move(to: pt(a)); path.addLine(to: pt(b))
                context.stroke(path, with: .color(.secondary), style: StrokeStyle(lineWidth: 5, lineCap: .round))
            }
            for (door, (a, b)) in doorSegs {
                var path = Path()
                path.move(to: pt(a)); path.addLine(to: pt(b))
                let color: Color = door.id == selected ? .orange : (door.kind == "door" ? .accentColor : .green)
                context.stroke(path, with: .color(color), style: StrokeStyle(lineWidth: 8, lineCap: .butt))
                let mid = pt((a + b) / 2)
                let badge = CGRect(x: mid.x - 11, y: mid.y - 11, width: 22, height: 22)
                context.fill(Circle().path(in: badge), with: .color(color))
                context.draw(Text("\(numbers[door.id] ?? 0)").font(.caption.bold()).foregroundColor(.white), at: mid)
            }
        }
        .background(Color(red: 0.95, green: 0.96, blue: 0.98))
    }

    /// A wall-like surface as a floor-plane segment along its local X axis (x, z).
    private func segment(_ s: CapturedRoom.Surface) -> (SIMD2<Float>, SIMD2<Float>) {
        let t = s.transform
        let c = SIMD2<Float>(t.columns.3.x, t.columns.3.z)
        let axis = simd_normalize(SIMD2<Float>(t.columns.0.x, t.columns.0.z) + SIMD2<Float>(1e-6, 0))
        let h = s.dimensions.x / 2
        return (c - axis * h, c + axis * h)
    }
}
