import SwiftUI

/// Room names to pick from: the rooms already on the hub's house plan (so a rescan keeps its name and replaces the
/// old one), then common ones. The last list is kept for when the hub can't be reached.
@MainActor
final class HouseNames: ObservableObject {
    /// Room name -> floor.
    @Published private var house = UserDefaults.standard.dictionary(forKey: "houseRooms") as? [String: Int] ?? [:]
    private static let common = ["Kitchen", "Living Room", "Dining Room", "Hallway", "Entry", "Bedroom", "Bathroom",
                                 "Office", "Laundry", "Closet", "Garage"]

    func load() async {
        guard HouseLink.isSetUp, let names = try? await HouseLink.roomNames(), !names.isEmpty else { return }
        // "Room 4" is a name the hub made up for a room nobody named.
        let real = names.filter {
            $0.name.range(of: #"^(room|area|scan)( \d+)?$"#, options: [.regularExpression, .caseInsensitive]) == nil
        }
        house = Dictionary(real.map { ($0.name, $0.floor) }, uniquingKeysWith: { first, _ in first })
        UserDefaults.standard.set(house, forKey: "houseRooms")
    }

    func suggestions(floor: Int, leavingOut used: [String]) -> [String] {
        let here = house.filter { $0.value == floor }.map(\.key).sorted()
        var seen = Set(used.map { $0.lowercased() })
        return (here + Self.common).filter { seen.insert($0.lowercased()).inserted }
    }
}

/// A name field with one-tap names under it.
struct RoomNamePicker: View {
    @Binding var text: String
    let suggestions: [String]

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            TextField("Room name", text: $text)
                .font(.title3)
                .textInputAutocapitalization(.words)
                .submitLabel(.done)
                .padding(12)
                .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 12))
            ScrollView {
                LazyVGrid(columns: [GridItem(.adaptive(minimum: 104), spacing: 8)], spacing: 8) {
                    ForEach(suggestions, id: \.self) { name in
                        Button { text = name } label: {
                            Text(name).lineLimit(1).minimumScaleFactor(0.75).frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .buttonBorderShape(.capsule)
                        .tint(text == name ? Color.accentColor : Color.primary)
                    }
                }
            }
            .frame(maxHeight: 190)
        }
    }
}

/// "Which room are you walking into?" and "Which room is this?", over the camera while the scan runs on.
struct RoomCard: View {
    let title: String
    let action: String
    let suggestions: [String]
    /// The room being left, to ask whether there is a wall between; nil when only naming.
    let openTo: String?
    let onDone: (String, Bool) -> Void
    let onClose: () -> Void

    @State private var name = ""
    @State private var openPlan = false

    var body: some View {
        CardFrame(title: title, onClose: onClose) {
            RoomNamePicker(text: $name, suggestions: suggestions)
            if let openTo {
                Toggle(isOn: $openPlan) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("No wall between them").font(.subheadline.weight(.semibold))
                        Text("Turn on when it's one open space with \(openTo).")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                }
            }
            Button { onDone(name, openPlan) } label: {
                Text(action).font(.headline).frame(maxWidth: .infinity).padding(.vertical, 8)
            }
            .buttonStyle(.borderedProminent)
            // An unnamed room is fine (name it later at the top); an open space has to say what the new part is.
            .disabled(name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && (openTo == nil || openPlan))
        }
    }
}

/// Where a door goes when you won't walk through it, and stairs you won't climb. One tap marks where the phone is.
struct DoorCard: View {
    @ObservedObject var controller: ScanController
    let onClose: () -> Void

    @State private var other = ""
    private let places = ["Closet", "Outside", "Garage", "Basement stairs"]

    var body: some View {
        CardFrame(title: "Where does this door go?", onClose: onClose) {
            Text("Stand in the doorway, then tap. Skip doors you walk through: those rooms join up on their own.")
                .font(.footnote).foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            LazyVGrid(columns: [GridItem(.flexible(), spacing: 8), GridItem(.flexible())], spacing: 8) {
                ForEach(places, id: \.self) { place in
                    choice(place) { controller.markDoor(leadsTo: place, outside: place == "Outside") }
                }
            }
            HStack {
                TextField("Somewhere else", text: $other)
                    .textInputAutocapitalization(.words)
                    .padding(10)
                    .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 10))
                Button("Mark") {
                    controller.markDoor(leadsTo: other, outside: false)
                    onClose()
                }
                .buttonStyle(.borderedProminent)
                .disabled(other.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
            Divider()
            Text("Open stairs you won't climb: stand at the first step.")
                .font(.footnote).foregroundStyle(.secondary)
            HStack(spacing: 8) {
                choice("Stairs go up") { controller.markStairs(.bottom) }
                choice("Stairs go down") { controller.markStairs(.top) }
            }
        }
    }

    private func choice(_ title: String, _ action: @escaping () -> Void) -> some View {
        Button {
            action()
            onClose()
        } label: {
            Text(title).lineLimit(1).minimumScaleFactor(0.8).frame(maxWidth: .infinity).padding(.vertical, 6)
        }
        .buttonStyle(.bordered)
    }
}

/// The card over the bottom of the camera.
private struct CardFrame<Content: View>: View {
    let title: String
    let onClose: () -> Void
    @ViewBuilder let content: () -> Content

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                Text(title).font(.headline)
                Spacer()
                Button(action: onClose) { Image(systemName: "xmark.circle.fill").font(.title2) }
                    .foregroundStyle(.secondary)
                    .accessibilityLabel("Close")
            }
            content()
        }
        .padding(18)
        .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 22))
        .padding(.horizontal, 10)
        .padding(.bottom, 8)
    }
}

/// The rooms finished so far in this scan. Tap one to fix its name.
struct FinishedRoomsSheet: View {
    @ObservedObject var controller: ScanController
    @Environment(\.dismiss) private var dismiss
    @State private var renaming: Int?
    @State private var name = ""

    var body: some View {
        NavigationStack {
            List {
                Section {
                    ForEach(Array(controller.finishedRooms.enumerated()), id: \.offset) { i, room in
                        Button {
                            name = room
                            renaming = i
                        } label: {
                            HStack {
                                Label(room, systemImage: "checkmark.circle.fill")
                                Spacer()
                                Image(systemName: "pencil").foregroundStyle(.secondary)
                            }
                        }
                        .foregroundStyle(.primary)
                    }
                } header: {
                    Text("Done")
                } footer: {
                    Text("Tap a room to change its name.")
                }
                Section("Scanning now") {
                    Label(controller.currentRoomName ?? "No name yet", systemImage: "viewfinder")
                }
                Section {
                    LabeledContent("Photos so far", value: "\(controller.photoCount)")
                }
            }
            .navigationTitle("Rooms in this scan")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("Close") { dismiss() } }
            }
            .alert("Room name", isPresented: Binding(get: { renaming != nil }, set: { if !$0 { renaming = nil } })) {
                TextField("Kitchen", text: $name)
                Button("Save") { if let i = renaming { controller.renameFinished(i, to: name) } }
                Button("Cancel", role: .cancel) {}
            }
        }
        .presentationDetents([.medium, .large])
    }
}
