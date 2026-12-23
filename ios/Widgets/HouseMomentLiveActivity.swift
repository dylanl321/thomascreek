import ActivityKit
import SwiftUI
import WidgetKit

/// The one thing the hub put on the Lock Screen (hub/lockscreen.py). It changes in place: the hub swaps what it
/// shows when something more important comes along.
struct HouseMomentLiveActivity: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: HouseMomentAttributes.self) { ctx in
            HStack(spacing: 12) {
                MomentIcon(state: ctx.state, size: 44)
                VStack(alignment: .leading, spacing: 2) {
                    Text(ctx.state.title).font(.headline).foregroundStyle(.white).lineLimit(2)
                    if let detail = ctx.state.detail {
                        Text(detail).font(.subheadline).foregroundStyle(.white.opacity(0.75)).lineLimit(1)
                    }
                }
                Spacer(minLength: 6)
                if let end = ctx.state.endsAt, end > .now {
                    Text(timerInterval: Date.now...end, countsDown: true)
                        .font(.title2.monospacedDigit().weight(.semibold)).foregroundStyle(.white)
                        .multilineTextAlignment(.trailing).frame(maxWidth: 96)
                }
            }
            .padding(.horizontal, 4)
            .padding(.vertical, 2)
            .activityBackgroundTint(momentBackground(ctx.state))
            .widgetURL(ctx.state.url)
        } dynamicIsland: { ctx in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    MomentIcon(state: ctx.state, size: 36).padding(.leading, 4)
                }
                DynamicIslandExpandedRegion(.center) {
                    Text(ctx.state.title).font(.headline).lineLimit(1)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    if let end = ctx.state.endsAt, end > .now {
                        Text(timerInterval: Date.now...end, countsDown: true)
                            .font(.headline.monospacedDigit()).frame(maxWidth: 64)
                    }
                }
                DynamicIslandExpandedRegion(.bottom) {
                    if let detail = ctx.state.detail {
                        Text(detail).font(.subheadline).foregroundStyle(.secondary).lineLimit(1)
                    }
                }
            } compactLeading: {
                Image(systemName: ctx.state.symbol).foregroundStyle(momentColor(ctx.state.tint))
            } compactTrailing: {
                if let end = ctx.state.endsAt, end > .now {
                    Text(timerInterval: Date.now...end, countsDown: true)
                        .monospacedDigit().frame(maxWidth: 56)
                } else {
                    Text(ctx.state.title).lineLimit(1).frame(maxWidth: 72)
                }
            } minimal: {
                Image(systemName: ctx.state.symbol).foregroundStyle(momentColor(ctx.state.tint))
            }
            .widgetURL(ctx.state.url)
            .keylineTint(momentColor(ctx.state.tint))
        }
    }
}

private struct MomentIcon: View {
    let state: HouseMomentAttributes.ContentState
    let size: CGFloat

    var body: some View {
        Image(systemName: state.symbol)
            .font(.system(size: size * 0.45, weight: .semibold))
            .foregroundStyle(.white)
            .frame(width: size, height: size)
            .background(momentColor(state.tint).opacity(state.urgent ? 0.9 : 0.35),
                        in: RoundedRectangle(cornerRadius: size * 0.27, style: .continuous))
    }
}

private func momentColor(_ tint: String) -> Color {
    switch tint {
    case "bad": return .red
    case "warn": return .orange
    case "good": return .green
    case "night": return .indigo
    default: return .blue
    }
}

private func momentBackground(_ state: HouseMomentAttributes.ContentState) -> Color {
    state.urgency == "safety" ? Color(red: 0.35, green: 0.05, blue: 0.06) : Color(red: 0.07, green: 0.1, blue: 0.13)
}
