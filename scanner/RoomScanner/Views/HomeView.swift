import RoomPlan
import SwiftUI

struct HomeView: View {
    @EnvironmentObject private var library: RoomLibrary
    @State private var scanning = false
    @State private var path: [ScanSummary] = []
    @State private var showingAbout = false
    @Environment(\.scenePhase) private var scenePhase

    private var lidarAvailable: Bool { RoomCaptureSession.isSupported }

    var body: some View {
        NavigationStack(path: $path) {
            Group {
                if library.scans.isEmpty {
                    ContentUnavailableView("No rooms yet", systemImage: "house",
                                           description: Text("Tap Scan a room, say which room it is, and walk around it."))
                } else {
                    List {
                        ForEach(library.scans) { scan in
                            NavigationLink(value: scan) { RoomRow(scan: scan) }
                        }
                        .onDelete { offsets in
                            library.delete(offsets.map { library.scans[$0] })
                        }
                    }
                    .listStyle(.plain)
                }
            }
            .navigationTitle("Room Scanner")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showingAbout = true } label: { Image(systemName: "info.circle") }
                        .accessibilityLabel("About Room Scanner")
                }
            }
            .sheet(isPresented: $showingAbout) { AboutView().environmentObject(library) }
            .navigationDestination(for: ScanSummary.self) { RoomDetailView(scan: $0) }
            .safeAreaInset(edge: .bottom) {
                VStack(spacing: 8) {
                    Button {
                        scanning = true
                    } label: {
                        Label("Scan a room", systemImage: "viewfinder")
                            .font(.title3.weight(.semibold))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 14)
                    }
                    .buttonStyle(.borderedProminent)
                    .buttonBorderShape(.capsule)
                    .disabled(!lidarAvailable)
                    if !lidarAvailable {
                        Text("Scanning needs an iPhone or iPad with LiDAR.")
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                    }
                }
                .padding(.horizontal, 20)
                .padding(.vertical, 12)
                .background(.bar)
            }
            .fullScreenCover(isPresented: $scanning) {
                ScanFlowView { summary in
                    scanning = false
                    library.reload()
                    if let summary { path = [summary] }
                }
                .environmentObject(library)
            }
            .onAppear { library.reload() }
            // Scans can be deleted or added in the Files app while we're in the background.
            .onChange(of: scenePhase) { _, phase in if phase == .active { library.reload() } }
        }
    }
}

struct RoomRow: View {
    let scan: ScanSummary

    var body: some View {
        HStack(spacing: 14) {
            Group {
                if let url = scan.thumbnailURL, let image = UIImage(contentsOfFile: url.path) {
                    Image(uiImage: image).resizable().scaledToFill()
                } else {
                    Image(systemName: "house").font(.title2).foregroundStyle(.secondary)
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                        .background(Color(.secondarySystemBackground))
                }
            }
            .frame(width: 88, height: 66)
            .clipShape(RoundedRectangle(cornerRadius: 10))

            VStack(alignment: .leading, spacing: 3) {
                Text(scan.name).font(.headline)
                Text(scan.createdAt, format: .dateTime.month().day().hour().minute())
                    .font(.subheadline).foregroundStyle(.secondary)
                if scan.roomCount > 1 {
                    Text("\(scan.roomCount) rooms").font(.caption).foregroundStyle(.secondary)
                }
            }
        }
        .padding(.vertical, 4)
    }
}

/// Version, scanning tips and where the files are.
struct AboutView: View {
    @EnvironmentObject private var library: RoomLibrary
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            List {
                Section("Scanning tips") {
                    tip("lightbulb", "Turn the lights on and open the blinds. RoomPlan struggles in the dark.")
                    tip("figure.walk", "Walk slowly along the walls and point at every corner, door and window.")
                    tip("arrow.down.to.line", "Tilt down now and then so it sees the floor and the furniture legs.")
                    tip("mappin.and.ellipse", "Open plan? Stand in each part and tap Mark area. Scan leaking through a doorway? Stand there and tap Not this room.")
                    tip("arrow.right.square", "Next room keeps the same session, so connected rooms line up on their own.")
                }
                Section("Your scans") {
                    LabeledContent("Scans", value: "\(library.scans.count)")
                    LabeledContent("Space used", value: ByteCountFormatter.string(fromByteCount: library.totalSize, countStyle: .file))
                    Text("Every scan is also in Files › On My iPhone › Room Scanner: Rooms has the unzipped folders, Exports the zips.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
                Section("About") {
                    LabeledContent("Version", value: PackageWriter.appVersion)
                    LabeledContent("Scan format", value: "Schema \(PackageFormat.currentSchemaVersion)")
                    LabeledContent("LiDAR", value: RoomCaptureSession.isSupported ? "Available" : "Not on this device")
                }
            }
            .navigationTitle("Room Scanner")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
            }
        }
    }

    private func tip(_ icon: String, _ text: String) -> some View {
        Label { Text(text) } icon: { Image(systemName: icon).foregroundStyle(.tint) }
    }
}
