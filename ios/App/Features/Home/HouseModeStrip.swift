import SwiftUI

/// Which mode the house is in and why, under Home's header (hub housemode.py). The hub works it out from the clock,
/// who is home, guest passes and the family board; Home, pushes and the TVs follow it. A grown-up taps to pick another
/// mode or put it back to automatic. A mode never changes a device: the suggested manual mode runs only on a tap.
struct HouseModeStrip: View {
    let mode: HouseModeNow
    @State private var picking = false

    var body: some View {
        Button { if mode.canSet == true { picking = true } } label: {
            HStack(spacing: 12) {
                Image(systemName: mode.symbol ?? "house").font(.body.weight(.semibold)).foregroundStyle(Theme.accent)
                    .frame(width: 34, height: 34).background(Theme.accent.opacity(0.14), in: Circle())
                VStack(alignment: .leading, spacing: 2) {
                    Text(mode.name).font(.subheadline.weight(.semibold)).foregroundStyle(Theme.fg)
                    if let why = mode.why, !why.isEmpty {
                        Text(why).font(.caption).foregroundStyle(Theme.dim).lineLimit(2)
                    }
                }
                Spacer(minLength: 8)
                if let next = mode.next, let clock = next.clock {
                    Text("\(next.name) at \(clock)").font(.caption2).foregroundStyle(Theme.dim).multilineTextAlignment(.trailing)
                }
                if mode.canSet == true {
                    Image(systemName: "chevron.right").font(.caption.weight(.semibold)).foregroundStyle(Theme.dim)
                }
            }
            .padding(.horizontal, 14).padding(.vertical, 10)
            .background(Theme.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        }
        .buttonStyle(.plain)
        .accessibilityLabel("House mode: \(mode.name). \(mode.why ?? "")")
        .sheet(isPresented: $picking) { HouseModePicker(mode: mode) }
    }
}

struct HouseModePicker: View {
    @Environment(HomeStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    let mode: HouseModeNow
    @State private var busy = false

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Text(mode.why ?? mode.name).font(.subheadline).foregroundStyle(Theme.dim)
                    if let suggest = mode.suggest {
                        Button {
                            store.perform("mode.run", target: suggest.modeId, done: "\(suggest.name) is on")
                            dismiss()
                        } label: {
                            Label("Run \(suggest.name)", systemImage: suggest.symbol ?? "sparkles")
                        }
                    }
                } footer: {
                    Text("A mode changes what Home, notifications and the TVs show. It never touches locks, heating or lights by itself.")
                }
                Section {
                    Button { pick("auto") } label: {
                        row("Automatic", symbol: "wand.and.stars", on: !mode.picked)
                    }
                    ForEach(mode.choices ?? []) { c in
                        Button { pick(c.id) } label: { row(c.name, symbol: c.symbol ?? "house", on: mode.picked && c.id == mode.id) }
                    }
                } header: {
                    Text("Pick a mode")
                } footer: {
                    Text("A pick holds for 3 hours. Bedtime holds until morning, and Away until someone is home.")
                }
            }
            .disabled(busy)
            .navigationTitle("House mode")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
        .presentationDetents([.medium, .large])
    }

    private func row(_ title: String, symbol: String, on: Bool) -> some View {
        HStack {
            Label(title, systemImage: symbol).foregroundStyle(Theme.fg)
            Spacer()
            if on { Image(systemName: "checkmark").foregroundStyle(Theme.accent) }
        }
    }

    private func pick(_ id: String) {
        busy = true
        Task {
            defer { busy = false }
            do {
                let r: HouseModeReply = try await HubClient.shared.post("/v1/house/mode", ["mode": id])
                if let m = r.houseMode { store.home?.houseMode = m }
                store.show(r.message ?? "House mode changed")
                dismiss()
            } catch { store.show(error.localizedDescription, isError: true) }
        }
    }
}
