import UserNotifications
import TVPhone

/// Adds the camera picture to an alert. The hub sends only a path (`image`); the picture is fetched
/// from the hub with this phone's own sign-in, so nothing private passes through Apple.
final class NotificationService: UNNotificationServiceExtension {
    private var handler: ((UNNotificationContent) -> Void)?
    private var best: UNMutableNotificationContent?
    private var task: Task<Void, Never>?
    private let lock = NSLock()  // the picture and the time cap race to finish; the first one wins

    override func didReceive(_ request: UNNotificationRequest, withContentHandler contentHandler: @escaping (UNNotificationContent) -> Void) {
        handler = contentHandler
        Task { await NotificationTidy.sweep() }  // a new alert is a good moment to drop expired ones
        let content = (request.content.mutableCopy() as? UNMutableNotificationContent) ?? UNMutableNotificationContent()
        best = content
        if TVPairPush.isPairing(title: content.title, userInfo: content.userInfo) {
            content.categoryIdentifier = TVPairPush.category
            if let id = TVPairPush.pairID(userInfo: content.userInfo) { content.userInfo["pair_id"] = id }
        }
        guard let path = content.userInfo["image"] as? String, path.hasPrefix("/v1/") else {
            contentHandler(content); return
        }
        // The alert never waits long for its picture: the words matter more than the photo, and a camera alert's
        // picture also arrives in the quiet replacement push. The doorbell waits least.
        let urgent = content.interruptionLevel == .timeSensitive || content.interruptionLevel == .critical
        let cap: Duration = urgent ? .milliseconds(1500) : .seconds(3)
        task = Task {
            // A repeat of the same alert replaces the one on screen (apns-collapse-id). The new
            // payload has to win, including its picture: ignore the cached download, and give the
            // attachment a new id so Notification Center doesn't keep the previous snapshot.
            if let data = try? await HubClient.shared.raw("GET", path, fresh: true), !data.isEmpty,
               let attachment = Self.attachment(data), !Task.isCancelled {
                self.finish(with: attachment)
            } else {
                self.finish()
            }
        }
        Task { [weak self] in
            try? await Task.sleep(for: cap)
            self?.task?.cancel()
            self?.finish()
        }
    }

    override func serviceExtensionTimeWillExpire() {
        task?.cancel()
        finish()
    }

    private func finish(with attachment: UNNotificationAttachment? = nil) {
        lock.lock()
        guard let h = handler, let c = best else { lock.unlock(); return }
        handler = nil
        if let attachment { c.attachments = [attachment] }
        lock.unlock()
        h(c)
    }

    private static func attachment(_ data: Data) -> UNNotificationAttachment? {
        let url = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString + ".jpg")
        do {
            try data.write(to: url)
            return try UNNotificationAttachment(identifier: UUID().uuidString, url: url, options: nil)
        } catch { return nil }
    }
}
