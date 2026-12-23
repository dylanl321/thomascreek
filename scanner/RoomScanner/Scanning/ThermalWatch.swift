import Foundation

/// Watches the phone's heat while scanning. LiDAR, the camera and RoomPlan together warm a phone
/// fast; at "serious" iOS starts throttling and at "critical" the scan can be killed.
@MainActor
final class ThermalWatch: ObservableObject {
    @Published private(set) var state = ProcessInfo.processInfo.thermalState

    private var observer: NSObjectProtocol?

    init() {
        observer = NotificationCenter.default.addObserver(
            forName: ProcessInfo.thermalStateDidChangeNotification, object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor in self?.state = ProcessInfo.processInfo.thermalState }
        }
    }

    deinit {
        if let observer { NotificationCenter.default.removeObserver(observer) }
    }

    /// One line for the scan screen, or nil while the phone is fine.
    var warning: String? {
        switch state {
        case .serious: return "Phone is getting hot: fewer photos until it cools. Finish this room soon."
        case .critical: return "Phone is too hot: photos stopped. Tap Done now to keep what's scanned."
        default: return nil
        }
    }
}
