import Foundation

/// Keep the last usable answer for this request only. A saved or failed read cannot confirm an empty state.
struct ScreenLoad<Value> {
    private(set) var key: String?
    private(set) var value: Value?
    private(set) var failure: String?
    private var request: UUID?

    var loading: Bool { request != nil }
    var confirmed: Bool { !loading && failure == nil && value != nil }

    mutating func begin(_ key: String) -> UUID {
        if self.key != key { value = nil }
        self.key = key
        failure = nil
        let id = UUID()
        request = id
        return id
    }

    mutating func finish(_ id: UUID, _ result: (value: Value, savedAt: Date?)?, failure: String?, keepPrevious: Bool = true) {
        guard request == id else { return }
        request = nil
        if let result {
            value = result.value
            self.failure = result.savedAt == nil ? nil : "Showing a saved copy. Recent changes may be missing."
        } else {
            if !keepPrevious { value = nil }
            self.failure = failure ?? "Couldn’t refresh. Try again."
        }
    }
}

enum PictureState {
    case connecting, playing, failed

    mutating func timeout() {
        if self == .connecting { self = .failed }
    }
}
