import SwiftUI

/// Voice notes during a scan: a toggle that stays on between scans, what the phone points at,
/// the words being heard, and a short "Saved" line after each note.
struct VoiceNotesBar: View {
    @ObservedObject var voice: VoiceRecorder
    var enabled: Bool

    /// Off until turned on once; then every scan starts listening.
    @AppStorage("voiceNotesOn") private var wantsVoice = false
    @State private var savedText: String?

    var body: some View {
        VStack(spacing: 8) {
            caption
            Button {
                voice.toggle()
                wantsVoice = voice.isOn
            } label: {
                Label(buttonTitle, systemImage: voice.isOn ? "mic.fill" : "mic")
                    .frame(maxWidth: .infinity).padding(.vertical, 8)
            }
            .buttonStyle(.bordered)
            .tint(voice.isOn ? Color.red : Color.white)
            .disabled(!enabled && !voice.isOn)
            .accessibilityHint("Say things like: this door leads to the basement stairs.")
        }
        .padding(.horizontal)
        .onAppear { if wantsVoice && enabled { voice.start() } }
        .onChange(of: voice.justSaved) { _, note in
            guard let note else { return }
            savedText = "Saved: \(note.target.kind == "none" ? "" : note.target.label + " · ")“\(note.text)”"
            voice.justSaved = nil
        }
        .onChange(of: enabled) { _, on in if !on { voice.stop() } }
    }

    private var buttonTitle: String {
        let count = voice.notes.count
        switch voice.state {
        case .listening: return count > 0 ? "Listening · \(count) saved" : "Listening… tap to stop"
        case .starting: return "Starting microphone…"
        default: return count > 0 ? "Voice notes · \(count) saved" : "Voice notes"
        }
    }

    @ViewBuilder private var caption: some View {
        if case .unavailable(let message) = voice.state {
            bubble { Text(message).font(.footnote) }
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
                        Text("Point at a door or a spot and say what it is: “this door leads to the basement stairs”, “this is the entryway”.")
                            .font(.footnote).foregroundStyle(.secondary).lineLimit(3)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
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
