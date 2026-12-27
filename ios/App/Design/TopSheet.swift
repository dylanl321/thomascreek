import SwiftUI
import UIKit

extension View {
    /// Like `.sheet(item:)`, but it also opens while another sheet or full-screen page is up, on top of it.
    /// SwiftUI holds a second sheet back until the first one closes, which made a scanned link look dead. What was
    /// open stays open underneath, so nothing typed there is lost. The content must not read objects from the
    /// environment: it isn't part of this view's tree.
    func topSheet<Item: Identifiable, Sheet: View>(item: Binding<Item?>, @ViewBuilder content: @escaping (Item) -> Sheet) -> some View {
        modifier(TopSheet(item: item, sheet: content))
    }
}

private struct TopSheet<Item: Identifiable, Sheet: View>: ViewModifier {
    @Binding var item: Item?
    let sheet: (Item) -> Sheet
    @State private var shown = Shown()

    @MainActor private final class Shown {
        weak var host: UIViewController?
    }

    func body(content: Content) -> some View {
        content.task(id: item?.id) { await update() }
    }

    /// Runs again when the item changes: closes the sheet of the last one, then opens this one.
    private func update() async {
        if let old = shown.host {
            shown.host = nil
            old.presentingViewController?.dismiss(animated: item == nil)
        }
        guard let item else { return }
        // Another sheet may be sliding in or out, or an alert may be up: wait until something can present.
        while !Task.isCancelled {
            if let top = Self.top() {
                let host = SheetHost(rootView: sheet(item).tint(Theme.accent))
                let id = item.id
                host.closed = { if self.item?.id == id { self.item = nil } }
                shown.host = host
                top.present(host, animated: true)
                return
            }
            try? await Task.sleep(for: .milliseconds(100))
        }
    }

    /// The page in front in the app's own window (the cats have a window above it), when it is ready to present.
    private static func top() -> UIViewController? {
        let windows = UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }.flatMap(\.windows)
        guard var vc = windows.first(where: { !($0 is CatWindow) && $0.rootViewController != nil })?.rootViewController else { return nil }
        while let next = vc.presentedViewController { vc = next }
        let busy = vc.isBeingPresented || vc.isBeingDismissed || vc is UIAlertController || vc.viewIfLoaded?.window == nil
        return busy ? nil : vc
    }
}

/// Says when it was closed, by its own button or by a swipe.
private final class SheetHost<Content: View>: UIHostingController<Content> {
    var closed: (() -> Void)?

    override func viewDidDisappear(_ animated: Bool) {
        super.viewDidDisappear(animated)
        if isBeingDismissed || presentingViewController == nil { closed?(); closed = nil }
    }
}
