import RoomPlan
import SwiftUI
import UIKit

/// Say which room it is -> scan -> saved package. No other questions.
struct ScanFlowView: View {
    @EnvironmentObject private var library: RoomLibrary
    let onDone: (ScanSummary?) -> Void

    @State private var text = ""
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
                Text("Which room is this?")
                    .font(.largeTitle.bold())
                Text("One line is enough: the room and how it connects.")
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
        let controller = ScanController(description: description)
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
    @State private var askingArea = false
    @State private var areaText = ""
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
                    if controller.areaCount > 0 {
                        Label("\(controller.areaCount)", systemImage: "mappin.and.ellipse")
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
                if case .failed(let message) = controller.phase {
                    Text(message)
                        .padding()
                        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 14))
                    Button("Close", action: onCancel).buttonStyle(.borderedProminent)
                }
                VoiceNotesBar(voice: controller.voice, enabled: voiceAllowed)
                Button {
                    areaText = ""
                    askingArea = true
                } label: {
                    Label("Mark area", systemImage: "mappin.and.ellipse")
                        .frame(maxWidth: .infinity).padding(.vertical, 8)
                }
                .buttonStyle(.bordered)
                .tint(.white)
                .disabled(controller.phase != .scanning)
                .padding(.horizontal)
                HStack(spacing: 14) {
                    Button {
                        nextText = ""
                        askingNext = true
                    } label: {
                        Label("Next room", systemImage: "arrow.right.square")
                            .frame(maxWidth: .infinity).padding(.vertical, 10)
                    }
                    .buttonStyle(.bordered)
                    .tint(.white)
                    Button {
                        controller.finish()
                    } label: {
                        Label("Done", systemImage: "checkmark")
                            .font(.headline)
                            .frame(maxWidth: .infinity).padding(.vertical, 10)
                    }
                    .buttonStyle(.borderedProminent)
                }
                .disabled(controller.phase != .scanning)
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
            Button("Scan it") { controller.nextRoom(description: nextText) }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Walk through, then keep scanning. The rooms are lined up automatically.")
        }
        .alert("What's here?", isPresented: $askingArea) {
            TextField("Dining nook", text: $areaText)
            Button("Part of this room") { controller.markArea(name: areaText, exclude: false) }
            Button("Not this room") { controller.markArea(name: areaText, exclude: true) }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Stand in the spot first. Big open space? Mark each part (kitchen, dining). "
                 + "Scan reaching through a doorway into a hall or the next room? Stand there and tap Not this room.")
        }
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
