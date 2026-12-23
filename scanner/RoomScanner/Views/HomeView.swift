import AVFoundation
import RoomPlan
import SwiftUI

struct HomeView: View {
    @EnvironmentObject private var library: RoomLibrary
    @EnvironmentObject private var hub: HubSync
    @State private var scanning = false
    @State private var path: [ScanSummary] = []
    @State private var showingAbout = false
    @State private var showingIntro = false
    @State private var cameraBlocked = false
    @AppStorage("introSeen") private var introSeen = false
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
                        let unsent = hub.isSetUp ? hub.unsent(library.scans) : []
                        if !unsent.isEmpty {
                            Button { hub.sendAll(library.scans, library: library) } label: {
                                Label(unsent.count == 1 ? "Send 1 scan to the hub" : "Send \(unsent.count) scans to the hub",
                                      systemImage: "arrow.up.circle.fill")
                            }
                        }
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
                    Button { showingIntro = true } label: { Image(systemName: "questionmark.circle") }
                        .accessibilityLabel("How to scan")
                }
                ToolbarItem(placement: .topBarTrailing) {
                    Button { showingAbout = true } label: { Image(systemName: "info.circle") }
                        .accessibilityLabel("About Room Scanner")
                }
            }
            .sheet(isPresented: $showingAbout) { AboutView().environmentObject(library) }
            .sheet(isPresented: $showingIntro) { IntroView { showingIntro = false; introSeen = true } }
            .alert("Camera access is off", isPresented: $cameraBlocked) {
                Button("Open Settings") {
                    if let url = URL(string: UIApplication.openSettingsURLString) { UIApplication.shared.open(url) }
                }
                Button("Not now", role: .cancel) {}
            } message: {
                Text("Room Scanner needs the camera to measure rooms. Turn on Camera for Room Scanner in Settings.")
            }
            .navigationDestination(for: ScanSummary.self) { RoomDetailView(scan: $0) }
            .safeAreaInset(edge: .bottom) {
                VStack(spacing: 8) {
                    Button(action: startScan) {
                        Label("Scan a room", systemImage: "viewfinder")
                            .font(.title3.weight(.semibold))
                            .frame(maxWidth: .infinity)
                            .padding(.vertical, 14)
                    }
                    .buttonStyle(.borderedProminent)
                    .buttonBorderShape(.capsule)
                    .disabled(!lidarAvailable)
                    if !lidarAvailable {
                        Text("Scanning needs an iPhone with LiDAR (a Pro model, iPhone 12 Pro or later).")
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
            .onAppear {
                library.reload()
                if !introSeen { showingIntro = true }
            }
            // Scans can be deleted or added in the Files app while we're in the background.
            .onChange(of: scenePhase) { _, phase in if phase == .active { library.reload() } }
        }
    }
}

extension HomeView {
    /// Checks camera access first, so a refused permission ends at Open Settings, not a black scan screen.
    func startScan() {
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized:
            scanning = true
        case .notDetermined:
            AVCaptureDevice.requestAccess(for: .video) { granted in
                DispatchQueue.main.async {
                    if granted { scanning = true } else { cameraBlocked = true }
                }
            }
        default:
            cameraBlocked = true
        }
    }
}

/// Three cards shown on first launch and from the ? button.
struct IntroView: View {
    let onDone: () -> Void
    @State private var page = 0

    private let cards: [(icon: String, title: String, text: String)] = [
        ("text.bubble", "Say which room it is",
         "One line, typed or dictated: the room and how it connects. \"Guest bath, through the door on the left wall of the bedroom.\""),
        ("figure.walk", "Walk the room slowly",
         "Lights on. Point at every wall, corner, door and window, and tilt down so it sees the floor. Photos are taken on their own."),
        ("mappin.and.ellipse", "Mark spots, then Next room or Done",
         "Open plan? Stand in each part and tap Mark, then This room is. In a doorway, Mark › Door to says where it goes. Next room keeps the same scan so rooms line up; going up or down stairs starts a new room on its own."),
    ]

    var body: some View {
        VStack(spacing: 20) {
            TabView(selection: $page) {
                ForEach(cards.indices, id: \.self) { i in
                    VStack(spacing: 18) {
                        Image(systemName: cards[i].icon)
                            .font(.system(size: 64))
                            .foregroundStyle(.tint)
                        Text(cards[i].title).font(.title.bold()).multilineTextAlignment(.center)
                        Text(cards[i].text).font(.body).foregroundStyle(.secondary).multilineTextAlignment(.center)
                    }
                    .padding(.horizontal, 32)
                    .tag(i)
                }
            }
            .tabViewStyle(.page(indexDisplayMode: .always))
            .indexViewStyle(.page(backgroundDisplayMode: .always))

            Button {
                if page < cards.count - 1 { withAnimation { page += 1 } } else { onDone() }
            } label: {
                Text(page < cards.count - 1 ? "Next" : "Start")
                    .font(.title3.weight(.semibold))
                    .frame(maxWidth: .infinity)
                    .padding(.vertical, 12)
            }
            .buttonStyle(.borderedProminent)
            .buttonBorderShape(.capsule)
            .padding(.horizontal, 24)
            .padding(.bottom, 24)
        }
        .padding(.top, 40)
        .onDisappear(perform: onDone)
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
                    tip("mappin.and.ellipse", "Open plan? Stand in each part and tap Mark › This room is. In a doorway, Mark › Door to says where it goes.")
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
