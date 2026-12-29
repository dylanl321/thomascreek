import SwiftUI
import Observation
import Speech
import AVFoundation

// Ask Thomas Creek: a floating mic on every screen opens a half-height panel. The screen behind stays
// visible and usable. Talk (speech is turned into text on the phone) or type; the hub does the rest.

@MainActor
@Observable
final class AssistantModel {
    static let shared = AssistantModel()

    struct Line: Identifiable, Hashable {
        enum Kind: Hashable { case me, house, error }
        let id = UUID()
        var kind: Kind
        var text: String
        var steps: [AskReply.Step] = []
        /// What the assistant will do once the confirm cards are answered.
        var then: [String] = []
        /// Tappable pages linked by the hub assistant.
        var links: [AskReply.PageLink] = []
    }
    struct Card: Identifiable, Hashable {
        var confirm: AskReply.Confirm
        var state: State = .waiting
        enum State: Hashable { case waiting, running, done, cancelled, failed(String) }
        var id: String { confirm.id }
    }

    var lines: [Line] = []
    var cards: [Card] = []
    var draft = ""
    var busy = false
    var listening = false
    var partial = ""
    var ready = false
    var speakReplies = true
    /// Where the app is (`tab/kind:id`), kept fresh by the floating button, so every question carries it.
    var place: String?
    /// The hub's chips for the screen `chipsPlace` (they work with the AI off too).
    var chips: [AskChip] = []
    var chipsPlace: String?
    private var chipsAt: [String: (Date, AskSuggestions)] = [:]
    /// The rest of a several-step ask, waiting on the cards of the last reply.
    private var thenSteps: [String] = []
    private var thenCards: Set<String> = []
    private var lastScreen: String?
    private var conversation: String?
    private var outcomes: [(id: String, ok: Bool, message: String?)] = []
    private var usedVoice = false

    private let synth = AVSpeechSynthesizer()
    private let engine = AVAudioEngine()
    private var recognizer: SFSpeechRecognizer? = SFSpeechRecognizer(locale: Locale.current) ?? SFSpeechRecognizer(locale: Locale(identifier: "en-US"))
    private var request: SFSpeechAudioBufferRecognitionRequest?
    private var task: SFSpeechRecognitionTask?
    private var silence: Task<Void, Never>?

    func checkReady() async { ready = await HubClient.shared.assistantReady() }

    /// The chips for this screen, from the hub (kept a minute per screen).
    func loadChips(place key: String) async {
        place = key
        if let hit = chipsAt[key], Date().timeIntervalSince(hit.0) < 60 { apply(hit.1, key); return }
        try? await Task.sleep(for: .milliseconds(250))   // a quick run through screens only asks for the last one
        guard !Task.isCancelled, let s = await HubClient.shared.askSuggestions(place: key) else { return }
        chipsAt[key] = (Date(), s)
        apply(s, key)
    }

    private func apply(_ s: AskSuggestions, _ key: String) {
        chips = s.chips; chipsPlace = key
        ready = s.ready
    }

    /// A chip tapped: a question goes to Ask, a "do" runs like its button, an "open" goes to the screen.
    func run(_ chip: AskChip, screen: String?, router: Router) {
        switch chip.kind {
        case "do":
            guard let r = chip.request else { return }
            lines.append(Line(kind: .me, text: chip.text))
            busy = true
            Task {
                do {
                    try await HubClient.shared.perform(r)
                    lines.append(Line(kind: .house, text: "Done.", steps: [.init(label: r.summary, status: "done")]))
                    chipsAt[place ?? ""] = nil
                    await HomeStore.shared.refreshAll()
                    if let p = place { await loadChips(place: p) }
                } catch HubClient.HubError.cancelled {
                    lines.append(Line(kind: .house, text: "Okay, not done."))
                } catch {
                    lines.append(Line(kind: .error, text: (error as? LocalizedError)?.errorDescription ?? "It didn't work."))
                }
                busy = false
            }
        case "open":
            guard let u = chip.url.flatMap(URL.init(string:)) else { return }
            router.showAssistant = false
            router.follow(u)
        default:
            send(chip.text, screen: screen)
        }
    }

    func greeting(for name: String?, kid: Bool) -> String {
        kid ? "Hi \(name ?? "there")! What do you want to do?" : "Hi \(name ?? "there"). What can I do?"
    }

    // MARK: asking

    func send(_ text: String, screen: String?, place: String? = nil, voice: Bool = false, quiet: Bool = false) {
        let t = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !t.isEmpty, !busy else { return }
        if !quiet { draft = "" }
        usedVoice = voice
        lastScreen = screen
        let where_ = place ?? self.place
        if !quiet { lines.append(Line(kind: .me, text: t)) }
        busy = true
        let done = outcomes
        outcomes = []
        Task {
            do {
                let r = try await HubClient.shared.ask(t, conversation: conversation, screen: screen, place: where_,
                                                       confirmed: done)
                conversation = r.conversationID
                lines.append(Line(kind: .house, text: r.reply, steps: r.steps.filter { $0.status != "confirm" }, then: r.then, links: r.links))
                cards += r.confirms.map { Card(confirm: $0) }
                thenSteps = r.confirms.isEmpty ? [] : r.then
                thenCards = Set(r.confirms.map(\.id))
                if r.changed { Task { await HomeStore.shared.refreshAll() } }
                if voice && speakReplies { speak(AskText.plain(r.reply)) }
                if let open = r.open, r.confirms.isEmpty, let url = URL(string: open.url) {
                    Task { @MainActor in
                        try? await Task.sleep(for: .milliseconds(350))
                        Router.shared.showAssistant = false
                        try? await Task.sleep(for: .milliseconds(350))
                        Router.shared.open(url)
                    }
                }
            } catch {
                outcomes = done + outcomes
                lines.append(Line(kind: .error, text: (error as? LocalizedError)?.errorDescription ?? "Something went wrong."))
            }
            busy = false
        }
    }

    func confirm(_ card: Card) {
        guard let i = cards.firstIndex(where: { $0.id == card.id }) else { return }
        cards[i].state = .running
        Task {
            do {
                try await HubClient.shared.perform(card.confirm)
                set(card.id, .done)
                outcomes.append((card.id, true, nil))
                Task { await HomeStore.shared.refreshAll() }
                carryOn()
            } catch HubClient.HubError.cancelled {
                set(card.id, .waiting)
            } catch {
                let m = (error as? LocalizedError)?.errorDescription ?? "It didn't work."
                set(card.id, .failed(m))
                outcomes.append((card.id, false, m))
                carryOn()
            }
        }
    }

    func cancel(_ card: Card) {
        set(card.id, .cancelled)
        outcomes.append((card.id, false, "cancelled by the person"))
        carryOn()
    }

    /// Once every card of a several-step reply is answered, the assistant goes on with the rest of the plan
    /// by itself (it is told what was confirmed). Nothing goes on if every card was cancelled or failed.
    private func carryOn() {
        guard !thenSteps.isEmpty,
              !cards.contains(where: { thenCards.contains($0.id) && ($0.state == .waiting || $0.state == .running) })
        else { return }
        let anyDone = cards.contains { thenCards.contains($0.id) && $0.state == .done }
        thenSteps = []; thenCards = []
        guard anyDone else { return }
        Task {
            while busy { try? await Task.sleep(for: .milliseconds(200)) }
            send("Go on with the rest.", screen: lastScreen, quiet: true)
        }
    }

    private func set(_ id: String, _ s: Card.State) {
        if let i = cards.firstIndex(where: { $0.id == id }) { cards[i].state = s }
    }

    func newConversation() {
        stopListening(send: false)
        synth.stopSpeaking(at: .immediate)
        lines = []; cards = []; outcomes = []; conversation = nil; thenSteps = []; thenCards = []
    }

    // MARK: voice

    func toggleListening(screen: String?) {
        if listening { stopListening(send: true, screen: screen) } else { Task { await startListening(screen: screen) } }
    }

    func startListening(screen: String?) async {
        guard !listening else { return }
        synth.stopSpeaking(at: .immediate)
        let speechOK = await withCheckedContinuation { c in SFSpeechRecognizer.requestAuthorization { c.resume(returning: $0 == .authorized) } }
        let micOK = await AVAudioApplication.requestRecordPermission()
        guard speechOK, micOK, let recognizer, recognizer.isAvailable else {
            lines.append(Line(kind: .error, text: "Turn on Microphone and Speech Recognition for Thomas Creek in Settings to talk."))
            return
        }
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playAndRecord, mode: .measurement, options: [.duckOthers, .defaultToSpeaker])
            try session.setActive(true, options: .notifyOthersOnDeactivation)
            // The Simulator's audio input times out inside AVAudioEngine and aborts the app (seen twice, even with an
            // input reported available); that abort cannot be caught, so there Talk only says so.
            #if targetEnvironment(simulator)
            try? session.setActive(false, options: .notifyOthersOnDeactivation)
            lines.append(Line(kind: .error, text: "Talking isn't available in the Simulator. Type your question instead."))
            return
            #endif
            // No usable input: say so instead of opening the audio engine, which aborts the app when the input
            // never answers.
            guard session.isInputAvailable, session.inputNumberOfChannels > 0 else {
                try? session.setActive(false, options: .notifyOthersOnDeactivation)
                lines.append(Line(kind: .error, text: "There's no microphone to listen with right now. Type your question instead."))
                return
            }
            let req = SFSpeechAudioBufferRecognitionRequest()
            req.shouldReportPartialResults = true
            // Keep audio on the phone where the phone can do it.
            if recognizer.supportsOnDeviceRecognition { req.requiresOnDeviceRecognition = true }
            req.addsPunctuation = true
            request = req
            let input = engine.inputNode
            let format = input.outputFormat(forBus: 0)
            // A format with no channels or no rate means the input did not start; a tap on it would fail.
            guard format.channelCount > 0, format.sampleRate > 0 else {
                request = nil
                try? session.setActive(false, options: .notifyOthersOnDeactivation)
                lines.append(Line(kind: .error, text: "The microphone didn't start. Try again in a moment, or type your question."))
                return
            }
            input.removeTap(onBus: 0)
            input.installTap(onBus: 0, bufferSize: 1024, format: format) { buf, _ in req.append(buf) }
            engine.prepare()
            try engine.start()
            partial = ""
            listening = true
            Haptics.tap()
            task = recognizer.recognitionTask(with: req) { [weak self] result, error in
                Task { @MainActor in
                    guard let self, self.listening else { return }
                    if let result {
                        self.partial = result.bestTranscription.formattedString
                        if result.isFinal { self.stopListening(send: true, screen: screen); return }
                        self.armSilence(screen: screen)
                    } else if error != nil {
                        self.stopListening(send: !self.partial.isEmpty, screen: screen)
                    }
                }
            }
            armSilence(screen: screen, first: true)
        } catch {
            stopListening(send: false)
            lines.append(Line(kind: .error, text: "The microphone isn't available right now."))
        }
    }

    /// Stop after a pause: 1.3 s once words have been heard, 6 s if nothing was said.
    private func armSilence(screen: String?, first: Bool = false) {
        silence?.cancel()
        let wait: UInt64 = first || partial.isEmpty ? 6_000_000_000 : 1_300_000_000
        silence = Task { [weak self] in
            try? await Task.sleep(nanoseconds: wait)
            guard !Task.isCancelled else { return }
            await MainActor.run { self?.stopListening(send: true, screen: screen) }
        }
    }

    func stopListening(send: Bool, screen: String? = nil) {
        guard listening else { return }
        listening = false
        silence?.cancel()
        engine.stop()
        engine.inputNode.removeTap(onBus: 0)
        request?.endAudio()
        task?.cancel()
        request = nil; task = nil
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
        let heard = partial
        partial = ""
        if send && !heard.isEmpty { self.send(heard, screen: screen, voice: true) }
    }

    private func speak(_ text: String) {
        guard !text.isEmpty else { return }
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio, options: [.duckOthers])
        try? AVAudioSession.sharedInstance().setActive(true)
        let u = AVSpeechUtterance(string: text)
        u.voice = AVSpeechSynthesisVoice(language: Locale.current.identifier.replacingOccurrences(of: "_", with: "-"))
            ?? AVSpeechSynthesisVoice(language: "en-US")
        u.rate = AVSpeechUtteranceDefaultSpeechRate * 1.05
        synth.speak(u)
    }
}

enum Haptics {
    @MainActor static func tap() { UIImpactFeedbackGenerator(style: .light).impactOccurred() }
}

// MARK: - floating button

/// The mic that floats above every tab. Tap opens the quick chat; press and hold opens it already listening.
struct AskButton: View {
    @Environment(Router.self) private var router
    @Environment(HomeStore.self) private var store
    private var model: AssistantModel { .shared }

    var body: some View {
        ZStack(alignment: .bottomTrailing) {
            // Always there, so the chips follow the screen even while the button is hidden.
            Color.clear.frame(width: 1, height: 1).allowsHitTesting(false)
            if (model.ready || hasQuick) && !router.showAssistant { button }
        }
        .task(id: router.screenKey) { await model.loadChips(place: router.screenKey) }
    }

    /// With the AI off the button stays for screens where the hub offers something the app can do itself.
    private var hasQuick: Bool {
        model.chipsPlace == router.screenKey && model.chips.contains { $0.kind != "ask" }
    }

    private var button: some View {
            Image(systemName: model.listening ? "waveform" : "mic.fill")
                .font(.system(size: 20, weight: .semibold))
                .foregroundStyle(Theme.onAccent)
                .frame(width: 52, height: 52)
                .background(tint, in: Circle())
                .shadow(color: .black.opacity(0.22), radius: 10, y: 4)
                .contentShape(Circle())
                .onTapGesture { router.showAssistant = true }
                .onLongPressGesture(minimumDuration: 0.35) {
                    router.showAssistant = true
                    if model.ready { Task { await model.startListening(screen: router.screenName) } }
                }
                .accessibilityLabel("Ask Thomas Creek")
                .accessibilityHint("Double-tap to open. Touch and hold to talk.")
                .accessibilityAddTraits(.isButton)
                .padding(.trailing, 16)
                // Above the "New version ready" banner while it shows: the button sat on the banner's close mark,
                // so the banner could not be put away.
                .padding(.bottom, AppUpdate.shared.showBanner ? 132 : 64)
                .transition(.scale.combined(with: .opacity))
    }

    private var tint: Color { store.role == .child ? (store.me?.style == .little ? Theme.little : Theme.kid) : Theme.accent }
}

// MARK: - panel

struct AssistantSheet: View {
    @Environment(Router.self) private var router
    @Environment(HomeStore.self) private var store
    @FocusState private var typing: Bool
    @State private var model = AssistantModel.shared

    var body: some View {
        VStack(spacing: 0) {
            header
            ScrollViewReader { proxy in
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 8) {
                        if model.lines.isEmpty {
                            bubble(.init(kind: .house, text: model.greeting(for: store.me?.person.name, kid: kid)))
                            suggestions
                        }
                        ForEach(model.lines) { bubble($0).id($0.id) }
                        ForEach(model.cards) { card($0).id($0.id) }
                        if model.busy { TypingDots().id("busy") }
                        if model.listening { listeningBubble.id("listen") }
                        Color.clear.frame(height: 1).id("end")
                    }
                    .padding(.horizontal, 14).padding(.vertical, 10)
                }
                .scrollDismissesKeyboard(.interactively)
                .onChange(of: model.lines.count) { withAnimation { proxy.scrollTo("end") } }
                .onChange(of: model.cards.count) { withAnimation { proxy.scrollTo("end") } }
                .onChange(of: model.busy) { withAnimation { proxy.scrollTo("end") } }
                .onChange(of: model.partial) { proxy.scrollTo("end") }
            }
            inputBar
        }
        .background(Theme.sheet)
        .presentationDetents([.fraction(0.46), .large])
        .presentationBackgroundInteraction(.enabled(upThrough: .fraction(0.46)))
        .presentationDragIndicator(.visible)
        .presentationCornerRadius(24)
        .onDisappear { model.stopListening(send: false) }
    }

    private var kid: Bool { store.role == .child }

    private var header: some View {
        HStack(spacing: 10) {
            Image("tc.home").resizable().scaledToFit().frame(width: 22, height: 22).foregroundStyle(Theme.accent)
            Text("Ask Thomas Creek").font(.headline)
            Spacer()
            if !model.lines.isEmpty {
                Button { model.newConversation() } label: { Image(systemName: "square.and.pencil").accessibilityLabel("New conversation") }
                    .accessibilityLabel("New conversation")
            }
            Button { model.speakReplies.toggle() } label: {
                Image(systemName: model.speakReplies ? "speaker.wave.2.fill" : "speaker.slash.fill")
            }
            .accessibilityLabel(model.speakReplies ? "Spoken replies on" : "Spoken replies off")
        }
        .foregroundStyle(Theme.fg)
        .padding(.horizontal, 16).padding(.top, 14).padding(.bottom, 6)
    }

    /// Chips for the screen behind the panel, from the hub. Without an answer yet (or away from home), the
    /// usual questions; with the AI off, only what the app can do itself.
    private var suggestions: some View {
        let fresh = model.chipsPlace == router.screenKey
        let fallback: [AskChip] = (kid
            ? ["Make my room lights purple", "What chores do I have left?", "Can I have more iPad time?"]
            : ["Turn off the downstairs lights", "What's for dinner?", "Was anyone at the front door today?", "Add milk to the shopping list"])
            .map { AskChip(kind: "ask", text: $0) }
        let chips = fresh ? model.chips : (model.ready ? fallback : [])
        return VStack(alignment: .leading, spacing: 6) {
            if !model.ready {
                Text("Ask is off on the hub right now." + (chips.isEmpty ? "" : " These still work:"))
                    .font(.footnote).foregroundStyle(Theme.dim)
            }
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(chips) { c in
                        Button { model.run(c, screen: router.screenName, router: router) } label: {
                            Label(c.text, systemImage: c.kind == "do" ? "bolt.fill" : (c.kind == "open" ? "arrow.up.right" : "sparkles"))
                                .labelStyle(ChipLabel(icon: c.kind != "ask"))
                                .font(.footnote).padding(.horizontal, 11).padding(.vertical, 7)
                                .background(Theme.card, in: Capsule()).overlay(Capsule().stroke(c.kind == "do" ? Theme.accent.opacity(0.5) : Theme.line))
                        }
                        .buttonStyle(.plain)
                        .disabled(model.busy || (c.kind == "ask" && !model.ready))
                    }
                }
            }
        }
    }

    @ViewBuilder private func bubble(_ l: AssistantModel.Line) -> some View {
        VStack(alignment: l.kind == .me ? .trailing : .leading, spacing: 4) {
            if !l.steps.isEmpty {
                FlowSteps(steps: l.steps)
            }
            Text(l.kind == .house ? AskText.rich(l.text) : AttributedString(l.text))
                .font(kid ? Theme.kidFont(16, .medium) : .body)
                .padding(.horizontal, 12).padding(.vertical, 9)
                .foregroundStyle(l.kind == .me ? Theme.onAccent : (l.kind == .error ? Theme.warn : Theme.fg))
                .background(l.kind == .me ? AnyShapeStyle(Theme.accent) : AnyShapeStyle(Theme.card),
                            in: RoundedRectangle(cornerRadius: 18, style: .continuous))
                .textSelection(.enabled)
                // Things the answer names ("the [kitchen lights](thomascreek://device/light.kitchen)") open in the app.
                .inAppLinks { router.showAssistant = false }
            if !l.links.isEmpty {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 6) {
                        ForEach(l.links) { link in
                            Button {
                                router.showAssistant = false
                                guard let url = URL(string: link.url) else { return }
                                Task { @MainActor in
                                    try? await Task.sleep(for: .milliseconds(350))
                                    router.open(url)
                                }
                            } label: {
                                HStack(spacing: 5) {
                                    if let sym = link.symbol {
                                        Image(systemName: sym).imageScale(.small)
                                    }
                                    Text(link.title).lineLimit(1)
                                    Image(systemName: "arrow.up.right").font(.caption2.weight(.bold))
                                }
                                .font(.footnote.weight(.semibold))
                                .foregroundStyle(Theme.accent)
                                .padding(.horizontal, 12).padding(.vertical, 7)
                                .background(Theme.card, in: Capsule())
                                .overlay(Capsule().stroke(Theme.accent.opacity(0.45), lineWidth: 1))
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
            if !l.then.isEmpty {
                VStack(alignment: .leading, spacing: 3) {
                    ForEach(l.then, id: \.self) { t in
                        Label("Then: " + t, systemImage: "circle.dotted").font(.caption).foregroundStyle(Theme.dim)
                    }
                }
                .accessibilityElement(children: .combine)
            }
        }
        .frame(maxWidth: .infinity, alignment: l.kind == .me ? .trailing : .leading)
        .padding(l.kind == .me ? .leading : .trailing, 40)
    }

    private var listeningBubble: some View {
        HStack(spacing: 8) {
            Image(systemName: "waveform").symbolEffect(.variableColor.iterative, options: .repeating)
            Text(model.partial.isEmpty ? "Listening…" : model.partial).foregroundStyle(model.partial.isEmpty ? Theme.dim : Theme.fg)
        }
        .padding(.horizontal, 12).padding(.vertical, 9)
        .background(Theme.card2, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .frame(maxWidth: .infinity, alignment: .trailing)
        .padding(.leading, 40)
    }

    @ViewBuilder private func card(_ c: AssistantModel.Card) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Label(c.confirm.summary, systemImage: c.confirm.kind == "faceid" ? "faceid" : "exclamationmark.circle")
                .font(.subheadline.weight(.semibold))
            switch c.state {
            case .waiting:
                HStack(spacing: 8) {
                    Button { model.confirm(c) } label: {
                        Text(c.confirm.kind == "faceid" ? "Confirm with Face ID" : (c.confirm.method == "DELETE" ? "Delete" : "Confirm"))
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .tint(c.confirm.method == "DELETE" ? Theme.crit : Theme.accent)
                    Button("Cancel") { model.cancel(c) }.buttonStyle(.bordered)
                }
            case .running: ProgressView().frame(maxWidth: .infinity)
            case .done: Label("Done", systemImage: "checkmark.circle.fill").font(.footnote).foregroundStyle(Theme.accent)
            case .cancelled: Text("Cancelled").font(.footnote).foregroundStyle(Theme.dim)
            case .failed(let m): Label(m, systemImage: "exclamationmark.triangle.fill").font(.footnote).foregroundStyle(Theme.warn)
            }
        }
        .padding(12)
        .background(Theme.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Theme.warn.opacity(0.35)))
        .padding(.trailing, 40)
    }

    private var inputBar: some View {
        HStack(spacing: 8) {
            TextField(kid ? "Ask the house…" : "Ask or tell the house…", text: $model.draft, axis: .vertical)
                .lineLimit(1...4)
                .focused($typing)
                .submitLabel(.send)
                .onSubmit { model.send(model.draft, screen: router.screenName) }
                .padding(.horizontal, 14).padding(.vertical, 10)
                .background(Theme.card, in: RoundedRectangle(cornerRadius: 22, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous).stroke(Theme.line))
            if !model.draft.isEmpty {
                Button { model.send(model.draft, screen: router.screenName) } label: {
                    Image(systemName: "arrow.up").font(.headline).foregroundStyle(Theme.onAccent)
                        .frame(width: 42, height: 42).background(Theme.accent, in: Circle())
                }
                .accessibilityLabel("Send")
                .disabled(model.busy)
            } else {
                Button { typing = false; model.toggleListening(screen: router.screenName) } label: {
                    Image(systemName: model.listening ? "stop.fill" : "mic.fill").font(.headline).foregroundStyle(Theme.onAccent)
                        .frame(width: 42, height: 42)
                        .background(model.listening ? Theme.crit : Theme.accent, in: Circle())
                }
                .accessibilityLabel(model.listening ? "Stop listening" : "Talk")
            }
        }
        .padding(.horizontal, 12).padding(.vertical, 8)
    }
}

/// A chip's icon only for the kinds that act or open something; questions read as plain text.
private struct ChipLabel: LabelStyle {
    let icon: Bool
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 4) {
            if icon { configuration.icon.imageScale(.small).foregroundStyle(Theme.accent) }
            configuration.title
        }
    }
}

/// What the hub did, as small chips above the reply ("Turn off basement lights ✓").
private struct FlowSteps: View {
    let steps: [AskReply.Step]
    var body: some View {
        VStack(alignment: .leading, spacing: 3) {
            ForEach(steps) { s in
                Label(s.label, systemImage: icon(s.status))
                    .font(.caption)
                    .foregroundStyle(s.status == "done" ? Theme.accent : Theme.warn)
            }
        }
    }
    private func icon(_ s: String) -> String {
        switch s { case "done": "checkmark.circle.fill"; case "denied": "hand.raised.fill"; default: "exclamationmark.triangle.fill" }
    }
}

private struct TypingDots: View {
    @State private var on = false
    var body: some View {
        HStack(spacing: 4) {
            ForEach(0..<3) { i in
                Circle().fill(Theme.dim).frame(width: 6, height: 6)
                    .opacity(on ? 1 : 0.3)
                    .animation(.easeInOut(duration: 0.5).repeatForever().delay(Double(i) * 0.15), value: on)
            }
        }
        .padding(.horizontal, 14).padding(.vertical, 12)
        .background(Theme.card, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
        .onAppear { on = true }
        .accessibilityLabel("Working on it")
    }
}
