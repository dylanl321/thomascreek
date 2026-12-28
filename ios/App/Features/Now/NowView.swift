import SwiftUI

/// The "Now" layout (Dylan, Dec 23: layout A). Home becomes one calm screen: a line about the house, the few cards
/// the hub's editor picked, today's plan and the controls this person uses. Anything else is one tap away in
/// Places, Watch, Family or Ask. It turns on per person with `SettingKey.nowLayout` until it has been walked through.
enum NowLayout {
    /// Grown-ups only; children and guests keep their own homes.
    @MainActor static var on: Bool {
        let role = HomeStore.shared.role
        guard role == .admin || role == .adult || role == .tablet else { return false }
        return SettingsStore.shared.bool(SettingKey.nowLayout)
    }
}

struct NowView: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router

    private var home: HomeSnapshot? { store.home }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                NowTopBar()
                NowAskBar()
                NowModeLine()
                if let mode = home?.houseMode { HouseModeStrip(mode: mode) }
                if let alert = store.doorAlert { DoorAlertCard(alert: alert) }
                if let bedtime = store.tvBedtime, bedtime.state != "unlocked" { TVBedtimeCard(notice: bedtime) }
                VPNNotice()
                if !store.reachable {
                    if store.role == .admin { OfflineCard() }
                } else {
                    // The editor's cards, without the "Right now" heading: the mode line above already says when.
                    RightNowSection(kid: true)
                }
                TodaySection()
                AppsDock()
                FavoritesSection()
                NowHandledLine()
                if let plan = home?.plan, plan.arranged, let why = plan.why {
                    Label("Arranged for now: \(why)", systemImage: "sparkles")
                        .font(.caption).foregroundStyle(Theme.dim).frame(maxWidth: .infinity)
                }
            }
            .padding(.top, 8)
            .screen()
        }
        .background(SkyBackdrop())
        .safeAreaInset(edge: .top, spacing: 0) { Color.clear.frame(height: 0).background(.bar) }
        .refreshable { await store.refreshAll() }
        .toolbar(.hidden, for: .navigationBar)
    }
}

/// The profile picture (settings, View as, House upkeep) and the inbox, with no house art taking up the screen.
struct NowTopBar: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router

    var body: some View {
        HStack(spacing: 12) {
            Button { router.showProfile = true } label: {
                Avatar(name: store.me?.person.name ?? "?", color: Color(hexString: store.me?.person.color), size: 40)
            }
            .accessibilityLabel("Profile and settings")
            Spacer()
            if store.me?.can(.systems) == true {
                Button { router.show(.systems) } label: {
                    Image(systemName: "wrench.and.screwdriver").font(.body.weight(.semibold))
                        .frame(width: 44, height: 44)
                }
                .accessibilityLabel("House upkeep")
            }
            Button { router.showInbox = true } label: {
                Image(systemName: "bell").font(.body.weight(.semibold)).frame(width: 44, height: 44)
            }
            .accessibilityLabel("Inbox")
        }
        .foregroundStyle(Theme.fg)
    }
}

/// Find or do anything: opens search, which hands plain questions on to Ask Thomas Creek.
struct NowAskBar: View {
    @Environment(Router.self) private var router

    var body: some View {
        HStack(spacing: 0) {
            Button { router.startSearch() } label: {
                HStack(spacing: 10) {
                    Image(systemName: "magnifyingglass")
                    Text("Ask or find anything")
                    Spacer()
                }
                .font(.body).foregroundStyle(Theme.dim)
                .padding(.vertical, 12).padding(.leading, 14)
                .contentShape(Rectangle())
            }
            Button { router.showAssistant = true } label: {
                Image(systemName: "mic.fill").foregroundStyle(Theme.accent).frame(width: 48, height: 44)
            }
            .accessibilityLabel("Ask by voice")
        }
        .buttonStyle(.plain)
        .background(Theme.card, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }
}

/// "Morning" and one line about the house: the mode, who's home and the weather right now.
struct NowModeLine: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(partOfDay).font(.largeTitle.weight(.bold)).foregroundStyle(Theme.fg)
            if !line.isEmpty {
                Button { router.follow(.weather) } label: {
                    Text(line).font(.subheadline).foregroundStyle(Theme.dim).multilineTextAlignment(.leading)
                }
                .buttonStyle(.plain)
            }
        }
        .accessibilityElement(children: .combine)
    }

    private var line: String {
        let home = store.home
        var bits: [String] = []
        // The house mode has its own strip under this line; a manual Home Assistant mode that's on still shows here.
        if home?.houseMode == nil, let mode = home?.modes?.first(where: { $0.active == true }) { bits.append(mode.name) }
        let people = home?.people ?? []
        let inside = people.filter { $0.home == true }.count
        if !people.isEmpty { bits.append(inside == 0 ? "Nobody home" : "\(inside) home") }
        if let w = home?.weather, let t = w.temp {
            bits.append([w.condition, "\(Int(t.rounded()))°"].compactMap { $0 }.joined(separator: " "))
        }
        return bits.joined(separator: " · ")
    }

    private var partOfDay: String {
        switch Calendar.current.component(.hour, from: .now) {
        case 4..<12: "Morning"
        case 12..<17: "Afternoon"
        case 17..<21: "Evening"
        default: "Night"
        }
    }
}

/// What the house is looking after on its own, folded into one quiet line. With the hub's editor (`handled`) it lists
/// what was held back and why; from an older hub it counts status items that aren't broken (broken ones reach the
/// Needs you card) and opens House upkeep.
struct NowHandledLine: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    @State private var showList = false

    var body: some View {
        if let handled = store.home?.handled, handled.count > 0 {
            row(handled.count == 1 ? "1 thing handled for you" : "\(handled.count) things handled for you") { showList = true }
                .sheet(isPresented: $showList) { HandledSheet(handled: handled).presentationDetents([.medium, .large]).personalStyle() }
        } else if store.me?.can(.systems) == true {
            let items = (store.home?.status.items ?? []).filter { $0.level != "bad" }
            if !items.isEmpty {
                row(items.count == 1 ? "1 thing being looked after" : "\(items.count) things being looked after") { router.show(.systems) }
            }
        }
    }

    private func row(_ text: String, _ action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Label { Text(text) } icon: { Image(systemName: "checkmark.circle").foregroundStyle(Theme.accent) }
                .font(.footnote).foregroundStyle(Theme.dim)
                .frame(maxWidth: .infinity, alignment: .leading).padding(.vertical, 6)
        }
        .buttonStyle(.plain)
    }
}

/// The list behind "handled for you": each card the editor held back, with the hub's reason.
struct HandledSheet: View {
    @Environment(HomeStore.self) private var store
    @Environment(Router.self) private var router
    @Environment(\.dismiss) private var dismiss
    let handled: Handled

    var body: some View {
        NavigationStack {
            List {
                ForEach(handled.items ?? []) { item in
                    VStack(alignment: .leading, spacing: 3) {
                        Text(item.title).font(.body)
                        if let why = item.reason ?? Self.label(item.by) { Text(why).font(.footnote).foregroundStyle(Theme.dim) }
                    }
                }
                if store.me?.can(.systems) == true {
                    Button("House upkeep") { dismiss(); router.show(.systems) }
                }
            }
            .navigationTitle("Handled for you")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { Button("Done") { dismiss() } }
        }
    }

    static func label(_ by: String?) -> String? {
        switch by {
        case "expire": "Its moment passed"
        case "merge": "Shown with another card about the same thing"
        case "fix": "Fixed itself"
        case "devices": "A device that isn't answering, hidden for now"
        case "mode": "Not for this house mode"
        case "learn": "You usually wave this away"
        case "place": "Better in the evening digest"
        default: nil
        }
    }
}
