import RoomPlan
import SwiftUI

struct RoomDetailView: View {
    @EnvironmentObject private var library: RoomLibrary
    @Environment(\.dismiss) private var dismiss
    /// The scan as it was when opened; `scan` below follows renames.
    let initial: ScanSummary

    @State private var loaded: LoadedScan?
    @State private var loadError: String?
    @State private var confirmingDelete = false
    @State private var renaming = false
    @State private var sizeText: String?
    /// Which storey the preview shows when the scan spans more than one (-1: all of them).
    @State private var storey = -1

    init(scan: ScanSummary) { initial = scan }

    private var scan: ScanSummary { library.scans.first { $0.id == initial.id } ?? initial }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 18) {
                ZStack {
                    if let loaded {
                        DollhouseView(rooms: previewRooms(loaded), colors: loaded.colors?.byIdentifier ?? [:])
                            .id(storey)   // rebuild the scene when the storey changes
                    } else if let loadError {
                        Text(loadError).foregroundStyle(.secondary).padding()
                    } else {
                        ProgressView()
                    }
                }
                .frame(height: 420)
                .frame(maxWidth: .infinity)
                .background(Color(red: 0.93, green: 0.95, blue: 0.98))
                .clipShape(RoundedRectangle(cornerRadius: 20))

                if let loaded, DollhouseScene.storeys(loaded.rooms).count > 1 {
                    Picker("Floor", selection: $storey) {
                        Text("All").tag(-1)
                        ForEach(DollhouseScene.storeys(loaded.rooms).indices, id: \.self) { i in
                            Text(Self.storeyName(i)).tag(i)
                        }
                    }
                    .pickerStyle(.segmented)
                }

                if !scan.description.isEmpty {
                    Text("“\(scan.description)”").font(.title3)
                }

                HStack(spacing: 18) {
                    stat("\(scan.roomCount)", scan.roomCount == 1 ? "room" : "rooms")
                    stat("\(scan.photoCount)", "photos")
                    if let loaded {
                        stat("\(loaded.rooms.reduce(0) { $0 + $1.objects.count })", "objects")
                        if let areas = loaded.manifest.areas, !areas.isEmpty {
                            stat("\(areas.count)", areas.count == 1 ? "marked area" : "marked areas")
                        }
                    }
                    if let sizeText { stat(sizeText, "on phone") }
                }

                HubSection(scan: scan)

                if let loaded {
                    let doorCount = DoorFinder.doors(in: loaded.rooms).count
                    NavigationLink {
                        DoorsView(scan: scan, loaded: loaded)
                    } label: {
                        Label(doorCount == 0 ? "Doors" : "Doors (\(doorCount)): where each one leads",
                              systemImage: "door.left.hand.open")
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.vertical, 10)
                    }
                    .buttonStyle(.bordered)
                    .buttonBorderShape(.capsule)
                }

                if let zip = scan.zipURL {
                    ShareLink(item: zip) {
                        Label("Send scan (AirDrop, Files…)", systemImage: "square.and.arrow.up")
                            .font(.headline)
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 12)
                    }
                    .buttonStyle(.borderedProminent)
                    .buttonBorderShape(.capsule)
                    Text("Also saved in Files › On My iPhone › Room Scanner › Exports.")
                        .font(.footnote).foregroundStyle(.secondary)
                }

                ObjectPhotoStrip(folder: scan.folder)

                if let entries = loaded?.colors?.rooms.flatMap(\.entries).filter({ $0.hex != nil }), !entries.isEmpty {
                    Text("Sampled colors").font(.headline)
                    LazyVGrid(columns: [GridItem(.adaptive(minimum: 92), spacing: 10)], spacing: 10) {
                        ForEach(entries) { entry in
                            VStack(spacing: 4) {
                                RoundedRectangle(cornerRadius: 8)
                                    .fill(Color(uiColor: UIColor(hex: entry.hex ?? "") ?? .gray))
                                    .frame(height: 40)
                                Text(Self.label(entry)).font(.caption2).foregroundStyle(.secondary)
                                    .lineLimit(1)
                            }
                        }
                    }
                }

                if let notes = loaded?.voiceNotes, !notes.isEmpty {
                    VoiceNotesList(notes: notes, roomNames: loaded?.manifest.rooms.map(\.name) ?? [])
                }
            }
            .padding()
        }
        .navigationTitle(scan.name)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu {
                    Button { renaming = true } label: { Label("Rename", systemImage: "pencil") }
                    Button(role: .destructive) { confirmingDelete = true } label: { Label("Delete", systemImage: "trash") }
                } label: { Image(systemName: "ellipsis.circle") }
                    .accessibilityLabel("More")
            }
        }
        .confirmationDialog("Delete \(scan.name)?", isPresented: $confirmingDelete, titleVisibility: .visible) {
            Button("Delete scan", role: .destructive) {
                library.delete(scan)
                dismiss()
            }
        } message: {
            Text("The scan, its photos and its zip are removed from this iPhone. Copies already sent elsewhere stay.")
        }
        .sheet(isPresented: $renaming) { RenameScanView(scan: scan).environmentObject(library) }
        .task {
            let current = scan
            // Decoding RoomPlan JSON for several rooms takes a moment; keep it off the main thread.
            do { loaded = try await Task.detached(priority: .userInitiated) { try LoadedScan.load(current) }.value }
            catch { loadError = "Couldn't open this scan: \(error.localizedDescription)" }
            let lib = library
            let bytes = await Task.detached { lib.size(of: current) }.value
            sizeText = ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
        }
    }

    private func previewRooms(_ loaded: LoadedScan) -> [CapturedRoom] {
        let groups = DollhouseScene.storeys(loaded.rooms)
        guard storey >= 0, storey < groups.count else { return loaded.rooms }
        return groups[storey].map { loaded.rooms[$0] }
    }

    static func storeyName(_ index: Int) -> String {
        ["Ground", "Upstairs", "Top"].indices.contains(index) ? ["Ground", "Upstairs", "Top"][index] : "Floor \(index + 1)"
    }

    /// "washerDryer" -> "Washer dryer"; walls and floors keep their kind.
    static func label(_ entry: ColorEntry) -> String {
        guard let category = entry.category else { return entry.kind.capitalized }
        var words = ""
        for ch in category {
            if ch.isUppercase { words.append(" ") }
            words.append(ch)
        }
        return words.prefix(1).uppercased() + words.dropFirst().lowercased()
    }

    private func stat(_ value: String, _ label: String) -> some View {
        VStack(alignment: .leading) {
            Text(value).font(.title2.bold())
            Text(label).font(.caption).foregroundStyle(.secondary)
        }
    }
}

/// Fix the room name and the one-line description after the scan.
struct RenameScanView: View {
    @EnvironmentObject private var library: RoomLibrary
    @Environment(\.dismiss) private var dismiss
    let scan: ScanSummary

    @State private var name = ""
    @State private var description = ""
    @State private var saving = false
    @State private var errorText: String?

    var body: some View {
        NavigationStack {
            Form {
                Section("Room name") {
                    TextField("Guest Bath", text: $name)
                        .textInputAutocapitalization(.words)
                }
                Section {
                    TextField("Guest bath, through the door on the left wall of the bedroom", text: $description, axis: .vertical)
                        .lineLimit(2...5)
                } header: {
                    Text("Description")
                } footer: {
                    Text("How the room connects to the others helps when the floor plan is put together.")
                }
                if let errorText {
                    Text(errorText).foregroundStyle(.red)
                }
            }
            .navigationTitle("Rename")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    if saving {
                        ProgressView()
                    } else {
                        Button("Save", action: save)
                            .disabled(name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    }
                }
            }
            .onAppear {
                name = scan.name
                description = scan.description
            }
        }
    }

    private func save() {
        saving = true
        Task { @MainActor in
            do {
                _ = try await library.rename(scan, name: name, description: description)
                dismiss()
            } catch {
                errorText = "Couldn't save: \(error.localizedDescription)"
            }
            saving = false
        }
    }
}
