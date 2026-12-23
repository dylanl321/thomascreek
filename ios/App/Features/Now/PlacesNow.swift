import SwiftUI

/// The top of Places in the Now layout: the rooms where something is going on, each in one line the hub wrote
/// (GET /v1/places, ranked: open or unlocked first, then playing, then lights). Quiet rooms stay in the floors below.
struct PlacesNow: View {
    @Environment(Router.self) private var router
    @Environment(HomeStore.self) private var store
    @State private var places: PlacesBody?

    var body: some View {
        let busy = (places?.rooms ?? []).filter { $0.rank > 0 }.prefix(5)
        Group {
            if !busy.isEmpty {
                SectionHeader("Going on now", live: true)
                VStack(spacing: 0) {
                    ForEach(Array(busy)) { room in
                        Button { router.go(.room(room.id)) } label: {
                            HStack(spacing: 10) {
                                Circle().fill(color(room.tone)).frame(width: 8, height: 8)
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(room.name).font(.body.weight(.semibold)).foregroundStyle(Theme.fg)
                                    Text(room.line).font(.subheadline).foregroundStyle(Theme.dim)
                                }
                                Spacer()
                                Image(systemName: "chevron.right").font(.footnote).foregroundStyle(Theme.dim)
                            }
                            .padding(.vertical, 10).contentShape(Rectangle())
                        }
                        .buttonStyle(.plain)
                        if room.id != busy.last?.id { Divider().overlay(Theme.line) }
                    }
                }
                .padding(.horizontal, 14)
                .background(Theme.card, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
            }
        }
        // Reload whenever the house changes (the snapshot moves on with every device event).
        .task(id: store.home?.generatedAt) { await load() }
    }

    private func load() async {
        if let b: PlacesBody = await hubQuiet("places", { try await HubClient.shared.get("/v1/places") }) { places = b }
    }

    private func color(_ tone: String?) -> Color {
        switch tone {
        case "warn": Theme.warn
        case "on": Theme.accent
        default: Theme.dim
        }
    }
}
