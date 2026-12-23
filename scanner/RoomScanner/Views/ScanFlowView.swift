import RoomPlan
import SwiftUI
import UIKit

/// Say which room it is -> scan -> saved package. No other questions.
struct ScanFlowView: View {
    @EnvironmentObject private var library: RoomLibrary
    let onDone: (ScanSummary?) -> Void

    @State private var text = ""
    @State private var walkthrough = false
    @State private var controller: ScanController?
    @State private var saving = false
    @State private var errorText: String?
    @State private var skippedText: String?
    @State private var savedSummary: ScanSummary?
    @FocusState private var focused: Bool

    var body: some View {
        ZStack {
            if let controller {
                ScanningScreen(controller: controller, onCancel: {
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
                Text(walkthrough ? "Where are you starting?" : "Which room is this?")
                    .font(.largeTitle.bold())
                Text(walkthrough ? "Optional. Walk through the rooms one after another; they're split up for you."
                                 : "One line is enough: the room and how it connects.")
                    .foregroundStyle(.secondary)
                TextField("Guest bath, through the door on the left wall of the bedroom", text: $text, axis: .vertical)
                    .font(.title3)
                    .lineLimit(2...5)
                    .padding(14)
                    .background(Color(.secondarySystemBackground), in: RoundedRectangle(cornerRadius: 14))
                    .focused($focused)
                    .submitLabel(.go)
                    .onSubmit(start)
                if !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                    Label("Saved as \(RoomLibrary.roomName(from: text))", systemImage: "tag")
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }
                Label("Tap the mic on the keyboard to say it instead of typing.", systemImage: "mic")
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                Toggle(isOn: $walkthrough) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Several rooms in one walk").font(.headline)
                        Text("Tap New room as you step into each room, no questions. Stairs start a new room on their own.")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                }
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
            .onAppear { focused = true }
        }
    }

    private func start() {
        focused = false
        let description = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let controller = ScanController(description: description, mode: walkthrough ? .walkthrough : .rooms)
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
                        skippedText = "RoomPlan couldn't build \(output.skippedRooms.joined(separator: ", ")). "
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

private struct ScanningScreen: View {
    @ObservedObject var controller: ScanController
    let onCancel: () -> Void

    @State private var askingNext = false
    @State private var nextText = ""
    @State private var marking = false
    @State private var showingRooms = false
    @State private var confirmingCancel = false
    @StateObject private var heat = ThermalWatch()
    @Environment(\.scenePhase) private var scenePhase

    /// Voice notes keep listening between rooms; they stop once the scan is done or failed.
    private var voiceAllowed: Bool {
        if case .failed = controller.phase { return false }
        return true
    }

    var body: some View {
        ZStack {
            RoomCaptureContainer(controller: controller)
                .ignoresSafeArea()

            VStack {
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
                    Button {
                        showingRooms = true
                    } label: {
                        Label(roomChip, systemImage: controller.level == 0 ? "square.split.bottomrightquarter" : "figure.stairs")
                            .font(.subheadline.weight(.semibold))
                            .lineLimit(1)
                            .padding(.horizontal, 12).padding(.vertical, 6)
                            .background(.ultraThinMaterial, in: Capsule())
                    }
                    .foregroundStyle(.primary)
                    if controller.areaCount + controller.markCount > 0 {
                        Label("\(controller.areaCount + controller.markCount)", systemImage: "mappin.and.ellipse")
                            .font(.subheadline.monospacedDigit())
                            .padding(.horizontal, 12).padding(.vertical, 6)
                            .background(.ultraThinMaterial, in: Capsule())
                    }
                    Label("\(controller.photoCount)", systemImage: "camera")
                        .font(.subheadline.monospacedDigit())
                        .padding(.horizontal, 12).padding(.vertical, 6)
                        .background(.ultraThinMaterial, in: Capsule())
                }
                .padding()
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
                    Text(notice)
                        .font(.footnote)
                        .padding(.horizontal, 12).padding(.vertical, 8)
                        .background(.ultraThinMaterial, in: Capsule())
                        .task(id: notice) {
                            // Keyed by the text, so a second notice gets its own 4 seconds.
                            try? await Task.sleep(for: .seconds(4))
                            if controller.notice == notice { controller.notice = nil }
                        }
                }
                Spacer()
                if controller.phase == .processing {
                    ProgressView("Processing…")
                        .padding()
                        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 14))
                }
                if controller.phase == .waitingForNextRoom {
                    VStack(spacing: 12) {
                        Text("\(controller.finishedRooms.last ?? "Room") is done.").font(.headline)
                        Text("Walk to \(controller.currentRoomName ?? "the next room") (or up or down the stairs), then tap Start.")
                            .multilineTextAlignment(.center)
                        Button {
                            controller.startNextRoom()
                        } label: {
                            Label("Start", systemImage: "viewfinder")
                                .font(.headline)
                                .frame(maxWidth: .infinity).padding(.vertical, 8)
                        }
                        .buttonStyle(.borderedProminent)
                    }
                    .padding()
                    .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 14))
                    .padding(.horizontal)
                }
                if case .failed(let message) = controller.phase {
                    Text(message)
                        .padding()
                        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 14))
                    Button("Close", action: onCancel).buttonStyle(.borderedProminent)
                }
                VoiceNotesBar(voice: controller.voice, enabled: voiceAllowed)
                Button {
                    marking = true
                } label: {
                    Label("Mark room, door or stairs", systemImage: "mappin.and.ellipse")
                        .frame(maxWidth: .infinity).padding(.vertical, 8)
                }
                .buttonStyle(.bordered)
                .tint(.white)
                .disabled(controller.phase != .scanning)
                .padding(.horizontal)
                HStack(spacing: 14) {
                    Button {
                        if controller.mode == .walkthrough {
                            controller.newRoomQuietly()
                        } else {
                            nextText = ""
                            askingNext = true
                        }
                    } label: {
                        Label(controller.mode == .walkthrough ? "New room" : "Next room", systemImage: "arrow.right.square")
                            .frame(maxWidth: .infinity).padding(.vertical, 10)
                    }
                    .buttonStyle(.bordered)
                    .tint(.white)
                    .disabled(controller.phase != .scanning)
                    Button {
                        controller.finish()
                    } label: {
                        Label("Done", systemImage: "checkmark")
                            .font(.headline)
                            .frame(maxWidth: .infinity).padding(.vertical, 10)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(controller.phase != .scanning && controller.phase != .waitingForNextRoom)
                }
                .padding()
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
        .confirmationDialog("Throw away this scan?", isPresented: $confirmingCancel, titleVisibility: .visible) {
            Button("Throw away", role: .destructive, action: onCancel)
            Button("Keep scanning", role: .cancel) {}
        } message: {
            Text("The rooms, photos and marked areas from this scan won't be saved. Tap Done to keep them.")
        }
        .alert("Which room is next?", isPresented: $askingNext) {
            TextField("Kitchen, through the opening behind the couch", text: $nextText)
            Button("Finish this room") { controller.nextRoom(description: nextText) }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("This room is finished first. Then walk to the next one and tap Start. The rooms are lined up automatically.")
        }
        .sheet(isPresented: $marking) {
            MarkSheet(controller: controller)
        }
        .sheet(isPresented: $showingRooms) {
            FinishedRoomsSheet(controller: controller)
        }
    }
}

private extension ScanningScreen {
    /// "Room 3 · Kitchen", or "Room 3" before it has a name.
    var roomChip: String {
        let number = "Room \(controller.finishedRooms.count + 1)"
        guard let name = controller.currentRoomName else { return number }
        return "\(number) · \(name)"
    }
}

private extension ScanningScreen {
    var isFailed: Bool {
        if case .failed = controller.phase { return true }
        return false
    }
}

private struct RoomCaptureContainer: UIViewRepresentable {
    let controller: ScanController

    func makeUIView(context: Context) -> RoomCaptureView { controller.captureView }
    func updateUIView(_ uiView: RoomCaptureView, context: Context) {}
}
