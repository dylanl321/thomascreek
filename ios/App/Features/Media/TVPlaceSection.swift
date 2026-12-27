import SwiftUI

/// Whose TV it is and where it stands: the kids' or everyone's, who it opens as, its room and the TV set the box is
/// plugged into. The hub lists every choice (`GET /v1/tvs/{id}/choices`) and keeps the answer
/// (`PATCH /v1/tvs/{id}/settings`); the TV follows within a few seconds.
struct TVPlaceSection: View {
    let detail: HubTvDetail
    /// Read the TV again after a change, so the page shows what the hub kept.
    let reload: () async -> Void

    @State private var choices: TVPlaceChoices?
    @State private var busy = false
    @State private var problem: String?
    @State private var naming = false
    @State private var screenName = ""

    private var kids: Bool { detail.tv.profile == "kids" }
    private var inputs: [String] { choices?.screens.first { $0.entityId == detail.screen?.entityId }?.inputs ?? [] }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            // An older hub has no choices to give: the section stays away rather than offer what can't be saved.
            if let choices {
                SectionHeader("Who and where")
                VStack(spacing: 0) {
                    Toggle(isOn: Binding(get: { kids }, set: { on in save(["profile": on ? "kids" : "adult"]) })) {
                        Text("Kids' TV").font(.subheadline)
                    }
                    .tint(Theme.accent)
                    .padding(.vertical, 9)
                    Divider().overlay(Theme.line)
                    row("Opens as", person(choices)) {
                        Button("Ask who's watching") { save(["opens_as": NSNull()]) }
                        ForEach(choices.canOpen(kids: kids)) { p in
                            Button(p.name) { save(["opens_as": p.id]) }
                        }
                    }
                    Divider().overlay(Theme.line)
                    row("Room", room(choices)) {
                        ForEach(choices.rooms) { r in Button(r.name) { save(["room": r.id]) } }
                    }
                    Divider().overlay(Theme.line)
                    row("Plugged into", detail.screen?.name ?? "Not set") {
                        ForEach(choices.screens) { s in
                            Button(s.name) { save(["screen": ["entity_id": s.entityId]]) }
                        }
                        Button("Another TV…") {
                            screenName = detail.screen?.entityId == nil ? detail.screen?.name ?? "" : ""
                            naming = true
                        }
                        if detail.screen != nil {
                            Button("Not plugged into a TV", role: .destructive) { save(["screen": NSNull()]) }
                        }
                    }
                    if let eid = detail.screen?.entityId, !inputs.isEmpty {
                        Divider().overlay(Theme.line)
                        row("Input", detail.screen?.input ?? "Don't switch") {
                            Button("Don't switch") { save(["screen": ["entity_id": eid]]) }
                            ForEach(inputs, id: \.self) { i in
                                Button(i) { save(["screen": ["entity_id": eid, "input": i]]) }
                            }
                        }
                    }
                }
                .padding(.horizontal, 14)
                .background(Theme.card, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
                .disabled(busy)
                Text(kids ? "Only children's channels, films and shows, whoever is watching."
                          : "A kids' TV shows only children's channels, films and shows.")
                    .font(.caption).foregroundStyle(Theme.dim)
            }
            if let problem { Text(problem).font(.caption).foregroundStyle(Theme.warn) }
        }
        .task(id: detail.tv.id) {
            choices = await hubQuiet("tvs/choices", { try await HubClient.shared.get("/v1/tvs/\(detail.tv.id)/choices") })
        }
        .alert("Which TV is it plugged into?", isPresented: $naming) {
            TextField("LG in the den", text: $screenName)
            Button("Save") {
                let name = screenName.trimmingCharacters(in: .whitespacesAndNewlines)
                if !name.isEmpty { save(["screen": ["name": String(name.prefix(80))]]) }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("For a TV that isn't in the list. The hub keeps its name; it can't switch that TV by itself.")
        }
    }

    private func person(_ choices: TVPlaceChoices) -> String {
        choices.people.first { $0.id == detail.opensAs }?.name ?? "Ask who's watching"
    }

    private func room(_ choices: TVPlaceChoices) -> String {
        guard let id = detail.tv.room, !id.isEmpty else { return "No room yet" }
        return choices.rooms.first { $0.id == id }?.name ?? id.replacingOccurrences(of: "_", with: " ").capitalized
    }

    private func row<Items: View>(_ label: String, _ value: String, @ViewBuilder items: () -> Items) -> some View {
        Menu(content: items) {
            HStack {
                Text(label).font(.subheadline).foregroundStyle(Theme.fg)
                Spacer(minLength: 16)
                Text(value).font(.subheadline).foregroundStyle(Theme.dim).multilineTextAlignment(.trailing)
                Image(systemName: "chevron.up.chevron.down").font(.caption).foregroundStyle(Theme.dim)
            }
            .padding(.vertical, 12)
            .contentShape(Rectangle())
        }
        .accessibilityLabel(label)
        .accessibilityValue(value)
    }

    private func save(_ change: [String: Any]) {
        guard !busy else { return }
        busy = true
        problem = nil
        Task {
            defer { busy = false }
            do {
                let body = try JSONSerialization.data(withJSONObject: change)
                _ = try await HubClient.shared.raw("PATCH", "/v1/tvs/\(detail.tv.id)/settings", body: body)
                await reload()
            } catch {
                problem = "Couldn't save that: \(error.localizedDescription)"
            }
        }
    }
}
