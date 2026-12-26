import SwiftUI

/// Voice notes during a scan: a switch that stays on between scans.
struct VoiceButton: View {
    @ObservedObject var voice: VoiceRecorder
    var enabled: Bool

    /// Off until turned on once; then every scan starts listening.
    @AppStorage("voiceNotesOn") private var wantsVoice = false

    var body: some View {
        Button {
            voice.toggle()
            wantsVoice = voice.isOn
        } label: {
            Label(title, systemImage: voice.isOn ? "mic.fill" : "mic")
                .lineLimit(1).minimumScaleFactor(0.8)
                .frame(maxWidth: .infinity).padding(.vertical, 8)
        }
        .buttonStyle(.bordered)
        .tint(voice.isOn ? Color.red : Color.white)
        .disabled(!enabled && !voice.isOn)
        .accessibilityHint("Say things like: this door leads to the basement stairs.")
        .onAppear { if wantsVoice && enabled { voice.start() } }
        .onChange(of: enabled) { _, on in if !on { voice.stop() } }
    }

    private var title: String {
        switch voice.state {
        case .listening: "Listening"
        case .starting: "Starting…"
        default: "Say it"
        }
    }
}

/// While listening: what the phone points at, the words being heard, and a short "Saved" line after each note.
struct VoiceCaption: View {
    @ObservedObject var voice: VoiceRecorder
    @State private var savedText: String?

    var body: some View {
        caption
            .onChange(of: voice.justSaved) { _, note in
                guard let note else { return }
                savedText = "Saved: \(note.target.kind == "none" ? "" : note.target.label + " · ")“\(note.text)”"
                voice.justSaved = nil
            }
    }

    @ViewBuilder private var caption: some View {
        if case .unavailable(let message) = voice.state {
            bubble { Text(message).font(.footnote) }
                .padding(.horizontal)
        } else if voice.state == .listening {
            bubble {
                VStack(alignment: .leading, spacing: 4) {
                    Label("Pointing at: \(voice.pointingAt.label)", systemImage: "scope")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    if !voice.partial.isEmpty {
                        Text(voice.partial).font(.callout).lineLimit(3)
                    } else if let savedText {
                        Text(savedText).font(.footnote).lineLimit(2)
                            .task(id: savedText) {
                                try? await Task.sleep(for: .seconds(4))
                                self.savedText = nil
                            }
                    } else {
                        Text("Point at something and say what it is: “this door goes to the basement stairs”.")
                            .font(.footnote).foregroundStyle(.secondary).lineLimit(3)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(.horizontal)
        } else {
            Color.clear.frame(height: 0)
        }
    }

    private func bubble<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        content()
            .padding(.horizontal, 12).padding(.vertical, 8)
            .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 12))
    }
}

/// The notes saved with a scan, on its detail screen: what was said and what it was pinned to.
struct VoiceNotesList: View {
    let notes: [VoiceNote]
    let roomNames: [String]

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Voice notes").font(.headline)
            ForEach(notes) { note in
                VStack(alignment: .leading, spacing: 2) {
                    Text("“\(note.text)”")
                    Text(detail(note)).font(.caption).foregroundStyle(.secondary)
                }
            }
        }
    }

    private func detail(_ note: VoiceNote) -> String {
        var parts: [String] = []
        if roomNames.count > 1, note.roomIndex < roomNames.count { parts.append(roomNames[note.roomIndex]) }
        if note.target.kind != "none" {
            var t = note.target.label
            if let d = note.target.distance { t += String(format: ", %.1f m away", d) }
            parts.append(t)
        }
        return parts.isEmpty ? "Not pointed at anything RoomPlan had found yet" : parts.joined(separator: " · ")
    }
}
