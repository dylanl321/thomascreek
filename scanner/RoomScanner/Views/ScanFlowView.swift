import RoomPlan
import SwiftUI
import UIKit

/// Say which room you start in -> walk, tapping Next room -> saved package.
struct ScanFlowView: View {
    @EnvironmentObject private var library: RoomLibrary
    let onDone: (ScanSummary?) -> Void

    @State private var text = ""
    /// Kept between scans: the next room is usually on the same floor.
    @AppStorage("scanFloor") private var floor = 0
    @State private var controller: ScanController?
    @State private var saving = false
    @State private var errorText: String?
    @State private var skippedText: String?
    @State private var savedSummary: ScanSummary?
    @StateObject private var names = HouseNames()

    var body: some View {
        ZStack {
            if let controller {
                ScanningScreen(controller: controller, names: names, onCancel: {
                    controller.cancel()
                    onDone(nil)
                })
            } else {
                describeScreen
            }
            if saving {
                Color.black.opacity(0.55).ignoresSafeArea()
                VStack(spacing: 14) {
                    ProgressView().controlSize(.large).tint(.white)
                    Text("Building your dollhouse…").font(.headline).foregroundStyle(.white)
                }
            }
        }
        .task { await names.load() }
        .alert("Something went wrong", isPresented: Binding(get: { errorText != nil }, set: { if !$0 { errorText = nil } })) {
            Button("OK") { onDone(nil) }
        } message: {
            Text(errorText ?? "")
        }
        .alert("Some rooms were left out", isPresented: Binding(get: { skippedText != nil }, set: { if !$0 { skippedText = nil } })) {
            Button("OK") { onDone(savedSummary) }
        } message: {
            Text(skippedText ?? "")
        }
    }

    private var describeScreen: some View {
        NavigationStack {
            VStack(alignment: .leading, spacing: 18) {
                Text("Which room are you in?").font(.largeTitle.bold())
                Text("Scan just this room, or keep walking and tap Next room each time you step into another one.")
                    .foregroundStyle(.secondary)
                Picker("Floor", selection: $floor) {
                    Text("Basement").tag(-1)
                    Text("Main floor").tag(0)
                    Text("Upstairs").tag(1)
                }
                .pickerStyle(.segmented)
                RoomNamePicker(text: $text, suggestions: names.suggestions(floor: floor, leavingOut: []))
                Spacer()
                Button(action: start) {
                    Label("Start scanning", systemImage: "viewfinder")
                        .font(.title3.weight(.semibold))
                        .frame(maxWidth: .infinity)
                        .padding(.vertical, 14)
                }
                .buttonStyle(.borderedProminent)
                .buttonBorderShape(.capsule)
            }
            .padding(24)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { onDone(nil) }
                }
            }
        }
    }

    private func start() {
        let controller = ScanController(name: text.trimmingCharacters(in: .whitespacesAndNewlines), startFloor: floor)
        controller.onComplete = { output in
            saving = true
            // Keep saving if the phone is locked or the app is left right after Done.
            let background = UIApplication.shared.beginBackgroundTask(withName: "Save scan")
            Task { @MainActor in
                defer { UIApplication.shared.endBackgroundTask(background) }
                do {
                    let summary = try await PackageWriter.write(output, library: library)
                    saving = false
                    if output.skippedRooms.isEmpty {
                        onDone(summary)
                    } else {
                        // The save overlay hid the notice; say it now, before showing the result.
                        savedSummary = summary
                        skippedText = "\(output.skippedRooms.joined(separator: ", ")) couldn't be built. "
                            + "Scan \(output.skippedRooms.count == 1 ? "it" : "them") again as a new scan."
                    }
                } catch {
                    saving = false
                    errorText = error.localizedDescription
                }
            }
        }
        self.controller = controller
    }
}

/// The camera, one name at the top and two big buttons: Next room and Done. Next room, a door and a new name open
/// a card at the bottom, so the scan keeps running and stays in view.
private struct ScanningScreen: View {
    @ObservedObject var controller: ScanController
    @ObservedObject var names: HouseNames
    let onCancel: () -> Void

    private enum Card { case next, rename, door }
    @State private var card: Card?
    @State private var showingRooms = false
    @State private var confirmingCancel = false
    @StateObject private var heat = ThermalWatch()
    @Environment(\.scenePhase) private var scenePhase

    private var isFailed: Bool {
        if case .failed = controller.phase { return true }
        return false
    }

    var body: some View {
        ZStack {
            RoomCaptureContainer(controller: controller)
                .ignoresSafeArea()

            VStack {
                topBar
                messages
                Spacer()
                if controller.phase == .processing {
                    ProgressView(controller.finishingScan ? "Saving your scan…" : "Saving \(controller.finishing). Keep walking.")
                        .padding()
                        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 14))
                }
                if case .failed(let message) = controller.phase {
                    Text(message)
                        .padding()
                        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 14))
                        .padding(.horizontal)
                    Button("Close", action: onCancel).buttonStyle(.borderedProminent)
                        .padding(.bottom)
                } else {
                    switch card {
                    case .next:
                        RoomCard(title: "Which room are you walking into?", action: "Start this room",
                                 suggestions: names.suggestions(floor: controller.floor, leavingOut: controller.usedNames),
                                 openTo: controller.currentRoomName ?? "this room",
                                 onDone: { name, open in
                                     controller.nextRoom(name: name, openPlan: open)
                                     card = nil
                                 }, onClose: { card = nil })
                    case .rename:
                        RoomCard(title: "Which room is this?", action: "Save",
                                 suggestions: names.suggestions(floor: controller.floor, leavingOut: controller.usedNames), openTo: nil,
                                 onDone: { name, _ in
                                     controller.renameCurrent(name)
                                     card = nil
                                 }, onClose: { card = nil })
                    case .door:
                        DoorCard(controller: controller) { card = nil }
                    case nil:
                        buttons
                    }
                }
            }
        }
        .onAppear {
            controller.start()
            // A room takes a minute or two of walking without touching the screen; don't let it lock.
            UIApplication.shared.isIdleTimerDisabled = true
        }
        .onDisappear { UIApplication.shared.isIdleTimerDisabled = false }
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { controller.returnedToForeground() }
        }
        .onChange(of: controller.askRoomName) { _, ask in
            guard ask else { return }
            card = .rename
            controller.askRoomName = false
        }
        .confirmationDialog("Throw away this scan?", isPresented: $confirmingCancel, titleVisibility: .visible) {
            Button("Throw away", role: .destructive, action: onCancel)
            Button("Keep scanning", role: .cancel) {}
        } message: {
            Text("The rooms and photos from this scan won't be saved. Tap Done to keep them.")
        }
        .sheet(isPresented: $showingRooms) {
            FinishedRoomsSheet(controller: controller)
        }
    }

    private var topBar: some View {
        HStack {
            Button("Cancel") {
                if controller.hasProgress, !isFailed {
                    confirmingCancel = true
                } else {
                    onCancel()
                }
            }
            .buttonStyle(.bordered)
            .tint(.white)
            Spacer()
            Button { card = .rename } label: {
                Label(controller.currentRoomName ?? "Name this room", systemImage: "pencil")
                    .font(.headline)
                    .lineLimit(1)
                    .padding(.horizontal, 14).padding(.vertical, 8)
                    .background(.ultraThinMaterial, in: Capsule())
            }
            .foregroundStyle(.primary)
            .disabled(isFailed || controller.finishingScan)
            .accessibilityHint("Change the name of the room you're scanning")
            Spacer()
            if controller.finishedRooms.isEmpty {
                Label("\(controller.photoCount)", systemImage: "camera")
                    .font(.subheadline.monospacedDigit())
                    .padding(.horizontal, 12).padding(.vertical, 6)
                    .background(.ultraThinMaterial, in: Capsule())
            } else {
                Button { showingRooms = true } label: {
                    Label("\(controller.finishedRooms.count) done", systemImage: "checkmark.circle.fill")
                        .font(.subheadline.monospacedDigit())
                        .padding(.horizontal, 12).padding(.vertical, 6)
                        .background(.ultraThinMaterial, in: Capsule())
                }
                .foregroundStyle(.primary)
            }
        }
        .padding()
    }

    @ViewBuilder private var messages: some View {
        if let alert = controller.alertNotice {
            Button { controller.alertNotice = nil } label: {
                Label(alert, systemImage: "exclamationmark.triangle.fill")
                    .font(.footnote)
                    .multilineTextAlignment(.leading)
                    .padding(12)
                    .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 12))
            }
            .buttonStyle(.plain)
            .padding(.horizontal)
            .accessibilityHint("Tap to dismiss")
        }
        if let warning = heat.warning {
            Label(warning, systemImage: "thermometer.high")
                .font(.footnote)
                .padding(.horizontal, 12).padding(.vertical, 8)
                .background(.orange.opacity(0.85), in: Capsule())
                .foregroundStyle(.white)
        }
        if let notice = controller.notice {
            HStack(spacing: 12) {
                Text(notice).font(.subheadline.weight(.semibold))
                if controller.lastMark != nil {
                    Button("Undo") { controller.undoLastMark() }.font(.subheadline)
                }
            }
            .padding(.horizontal, 14).padding(.vertical, 10)
            .background(.ultraThinMaterial, in: Capsule())
            .padding(.horizontal)
            .task(id: notice) {
                // Keyed by the text, so a second notice gets its own 5 seconds.
                do { try await Task.sleep(for: .seconds(5)) } catch { return }
                if controller.notice == notice { controller.clearNotice() }
            }
        }
    }

    private var buttons: some View {
        VStack(spacing: 12) {
            VoiceCaption(voice: controller.voice)
            HStack(spacing: 12) {
                VoiceButton(voice: controller.voice, enabled: !isFailed)
                Button { card = .door } label: {
                    Label("Door or stairs", systemImage: "door.left.hand.open")
                        .lineLimit(1).minimumScaleFactor(0.8)
                        .frame(maxWidth: .infinity).padding(.vertical, 8)
                }
                .buttonStyle(.bordered)
                .tint(.white)
                .disabled(controller.phase != .scanning)
            }
            .padding(.horizontal)
            HStack(spacing: 12) {
                Button { card = .next } label: {
                    Label("Next room", systemImage: "arrow.right")
                        .font(.headline)
                        .frame(maxWidth: .infinity).padding(.vertical, 12)
                }
                .buttonStyle(.borderedProminent)
                .disabled(controller.phase != .scanning)
                Button { controller.finish() } label: {
                    Label("Done", systemImage: "checkmark")
                        .font(.headline)
                        .frame(maxWidth: .infinity).padding(.vertical, 12)
                }
                .buttonStyle(.bordered)
                .tint(.white)
                .disabled(controller.phase != .scanning)
            }
            .padding(.horizontal)
            .padding(.bottom)
        }
    }
}

private struct RoomCaptureContainer: UIViewRepresentable {
    let controller: ScanController

    func makeUIView(context: Context) -> RoomCaptureView { controller.captureView }
    func updateUIView(_ uiView: RoomCaptureView, context: Context) {}
}
