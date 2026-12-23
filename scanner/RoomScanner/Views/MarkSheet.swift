import SwiftUI

/// "Mark" during a scan: name the spot you're standing in, cut off what isn't this room, say where
/// a doorway goes, or mark the ends of the stairs. Every choice records where the phone is now.
struct MarkSheet: View {
    @ObservedObject var controller: ScanController
    @Environment(\.dismiss) private var dismiss

    @State private var name = ""
    @FocusState private var focused: Bool

    /// Rooms already scanned this session first, then a few common places.
    private var suggestions: [String] {
        let common = ["Hallway", "Kitchen", "Living Room", "Bedroom", "Bathroom", "Garage", "Basement stairs", "Closet"]
        var seen = Set<String>()
        return (controller.finishedRooms + common).filter { seen.insert($0.lowercased()).inserted }
    }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("Kitchen, dining nook, hallway…", text: $name)
                        .focused($focused)
                        .submitLabel(.done)
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack {
                            ForEach(suggestions, id: \.self) { s in
                                Button(s) { name = s }
                                    .buttonStyle(.bordered)
                                    .buttonBorderShape(.capsule)
                                    .controlSize(.small)
                            }
                        }
                    }
                } header: {
                    Text("Name (optional)")
                } footer: {
                    Text("Stand in the spot first. Every mark uses where the phone is right now.")
                }

                Section("Where I'm standing") {
                    choice("This room is \(label)", systemImage: "mappin.and.ellipse") {
                        controller.markArea(name: name, exclude: false)
                    }
                    choice("Not this room (cut it off)", systemImage: "scissors") {
                        controller.markArea(name: name, exclude: true)
                    }
                }

                Section {
                    choice("Door to \(label)", systemImage: "door.left.hand.open") {
                        controller.markDoor(leadsTo: name, outside: false)
                    }
                    choice("Door to outside", systemImage: "tree") {
                        controller.markDoor(leadsTo: name.isEmpty ? "Outside" : name, outside: true)
                    }
                } header: {
                    Text("In a doorway")
                } footer: {
                    Text("Stand in the doorway. You can change where each door goes after the scan too.")
                }

                Section {
                    choice("Bottom of the stairs", systemImage: "figure.stairs") {
                        controller.markStairs(.bottom)
                    }
                    choice("Top of the stairs", systemImage: "figure.stairs") {
                        controller.markStairs(.top)
                    }
                } header: {
                    Text("Stairs")
                } footer: {
                    Text("Going up or down a floor starts a new room on its own, so keep walking.")
                }
            }
            .navigationTitle("Mark")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
            }
        }
    }

    private var label: String {
        let t = name.trimmingCharacters(in: .whitespacesAndNewlines)
        return t.isEmpty ? "…" : t
    }

    private func choice(_ title: String, systemImage: String, action: @escaping () -> Void) -> some View {
        Button {
            action()
            dismiss()
        } label: {
            Label(title, systemImage: systemImage)
        }
    }
}

/// The rooms finished so far in this scan, from the progress chip.
struct FinishedRoomsSheet: View {
    @ObservedObject var controller: ScanController
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                Section("Done") {
                    if controller.finishedRooms.isEmpty {
                        Text("None yet").foregroundStyle(.secondary)
                    }
                    ForEach(Array(controller.finishedRooms.enumerated()), id: \.offset) { i, name in
                        Label("\(i + 1). \(name)", systemImage: "checkmark.circle.fill")
                    }
                }
                Section("Now") {
                    Label("\(controller.finishedRooms.count + 1). \(controller.currentRoomName ?? "Unnamed room")",
                          systemImage: "viewfinder")
                    if controller.level != 0 {
                        Label(LevelWatcher.levelName(controller.level), systemImage: "figure.stairs")
                    }
                }
            }
            .navigationTitle("Rooms in this scan")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("Close") { dismiss() } }
            }
        }
        .presentationDetents([.medium])
    }
}
