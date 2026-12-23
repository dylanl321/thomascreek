import SwiftUI

/// "Dinner's ready": one tap pauses the TVs, announces on the speakers, flashes the lights and pushes the family.
/// The hub decides what that touches (GET /v1/dinner) and says it under the button; "Dinner's over" starts the
/// TVs again. Grown-ups only: the card hides itself when the hub says no.
struct DinnerCallCard: View {
    @Environment(HomeStore.self) private var store
    @State private var info: DinnerCall?
    @State private var phrase: String?
    @State private var busy = false

    var body: some View {
        if let info {
            VStack(alignment: .leading, spacing: 12) {
                HStack(spacing: 12) {
                    Text("🍽️").font(.system(size: 34))
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Dinner's ready").font(.system(.title3, design: .rounded, weight: .bold))
                        Text(info.active.map(activeLine) ?? info.summary)
                            .font(.subheadline).foregroundStyle(Theme.dim)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                }
                if info.active == nil {
                    ScrollView(.horizontal, showsIndicators: false) {
                        HStack(spacing: 8) {
                            ForEach(info.phrases) { p in
                                ChipButton(title: "\(p.emoji) \(short(p))", active: chosen(info) == p.text) { phrase = p.text }
                            }
                        }
                    }
                    PrimaryButton(title: "Call everyone", symbol: "bell.and.waves.left.and.right.fill", color: .orange) { ring(info) }
                        .disabled(busy)
                } else {
                    PrimaryButton(title: "Dinner's over", symbol: "play.fill") { over() }
                        .disabled(busy)
                }
            }
            .card()
        } else {
            Color.clear.frame(height: 0).task { await load() }
        }
    }

    private func load() async {
        // A 403 (a child, a guest) or an older hub without the route simply leaves the card out.
        info = try? await HubClient.shared.get("/v1/dinner")
    }

    private func chosen(_ info: DinnerCall) -> String? { phrase ?? info.phrases.first?.text }

    private func short(_ p: DinnerCall.Phrase) -> String {
        switch p.id {
        case "dinner": return "Dinner"
        case "breakfast": return "Breakfast"
        case "lunch": return "Lunch"
        case "five": return "5 minutes"
        default: return String(p.text.prefix(18))
        }
    }

    private func activeLine(_ a: DinnerCall.Active) -> String {
        let who = a.by.map { "\($0) called everyone" } ?? "Everyone was called"
        let paused = a.tvs + a.players
        if paused.isEmpty { return "\(who). Tap when dinner's over." }
        return "\(who). Paused: \(paused.joined(separator: ", ")). Tap to start them again."
    }

    private func ring(_ info: DinnerCall) {
        busy = true
        Task {
            defer { busy = false }
            do {
                var body: [String: Any] = [:]
                if let t = chosen(info) { body["text"] = t }
                let r: DinnerReply = try await HubClient.shared.post("/v1/dinner", body)
                UINotificationFeedbackGenerator().notificationOccurred(.success)
                store.show(r.dryRun == true ? "Practice mode" : "Everyone's called", r.message)
                await load()
            } catch { store.show(error.localizedDescription, isError: true) }
        }
    }

    private func over() {
        busy = true
        Task {
            defer { busy = false }
            do {
                let r: DinnerReply = try await HubClient.shared.post("/v1/dinner/over")
                store.show(r.dryRun == true ? "Practice mode" : "Dinner's over", r.message)
                await load()
            } catch { store.show(error.localizedDescription, isError: true); await load() }
        }
    }
}
