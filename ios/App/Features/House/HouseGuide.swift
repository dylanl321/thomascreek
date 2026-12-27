import CryptoKit
import Network
import SwiftUI
import WebKit

/// The house guide (breakers, water, "what is broken?" steps) kept on this phone, so it opens with no internet.
///
/// The hub lists every page and photo by its hash; the phone downloads the ones it doesn't have and swaps to the
/// new list only when all of them are here, so an interrupted download never leaves a half guide.
@MainActor
@Observable
final class HouseGuide {
    static let shared = HouseGuide()

    /// The guide on this phone. Nil until the first full download.
    private(set) var saved: HouseGuideList?
    /// 0...1 while downloading.
    private(set) var progress: Double?
    private(set) var failure: String?
    private var running: Task<Void, Never>?
    private var checkedAt: Date = .distantPast
    private var owner = ""

    private static let listFile = "guide_list.json"
    private static let notesFile = "guide_notes.json"
    nonisolated private static func fileName(_ sha: String) -> String { "guide_" + sha }

    private init() { loadSaved() }

    private func loadSaved() {
        owner = OfflineCache.owner
        saved = OfflineCache.loadFile(Self.listFile, kind: .kept, category: .house)
            .flatMap { try? JSONDecoder().decode(HouseGuideList.self, from: $0) }
    }

    /// Get the guide up to date. `quietly`: started by the app, so at most hourly and not over cellular unless
    /// this person lets downloads use it.
    func sync(quietly: Bool = false) async {
        if owner != OfflineCache.owner { loadSaved() }   // the phone changed hands: the last person's copy is gone
        if quietly {
            guard HomeStore.shared.home?.feature("house_guide").map({ $0.hidden != true }) == true,
                  Date.now.timeIntervalSince(checkedAt) > 3600 else { return }
            if !AppSettings.downloadOnCellular, await Self.metered() { return }
        }
        guard HubClient.viewAs == nil else { return }
        if let running { await running.value; return }
        let t = Task { await self.run() }
        running = t
        await t.value
        running = nil
    }

    private func run() async {
        failure = nil
        defer { progress = nil }
        do {
            let list: HouseGuideList = try await HubClient.shared.get("/v1/house-guide")
            let missing = list.files.filter { !Self.have($0.sha) }
            if !missing.isEmpty {
                progress = 0
                let total = max(1, missing.reduce(0) { $0 + $1.bytes })
                var done = 0
                try await withThrowingTaskGroup(of: Int.self) { group in
                    var next = missing.makeIterator()
                    for _ in 0..<4 { if let f = next.next() { group.addTask { try await Self.download(f) } } }
                    while let n = try await group.next() {
                        done += n
                        progress = Double(done) / Double(total)
                        if let f = next.next() { group.addTask { try await Self.download(f) } }
                    }
                }
            }
            _ = try? await notes()
            // The pages on screen may still be the last version's: its files stay until the next update.
            let keep = Set((list.files + (saved?.files ?? [])).map(\.sha))
            OfflineCache.storeFile(try JSONEncoder().encode(list), name: Self.listFile, kind: .kept, category: .house)
            saved = list
            checkedAt = .now
            Self.tidy(keep)
        } catch {
            failure = saved == nil ? "The house guide isn't on this phone yet. Connect to home once and it stays here." : nil
        }
    }

    nonisolated private static func have(_ sha: String) -> Bool {
        FileManager.default.fileExists(atPath: OfflineCache.fileURL(fileName(sha), kind: .kept, category: .house).path)
    }

    nonisolated private static func download(_ f: HouseGuideList.File) async throws -> Int {
        let d = try await HubClient.shared.raw("GET", "/v1/house-guide/file/\(f.sha)", timeout: 60)
        guard SHA256.hash(data: d).map({ String(format: "%02x", $0) }).joined() == f.sha else {
            throw HubClient.HubError.server(0, "A page of the house guide didn't arrive whole.")
        }
        OfflineCache.storeFile(d, name: fileName(f.sha), kind: .kept, category: .house)
        return f.bytes
    }

    private static func tidy(_ keep: Set<String>) {
        for f in OfflineCache.allFiles(OfflineCache.dir(.kept, OfflineCache.Category.house.rawValue)) {
            let n = f.url.lastPathComponent
            guard n.hasPrefix("guide_"), n != listFile, n != notesFile, !keep.contains(String(n.dropFirst(6))) else { continue }
            try? FileManager.default.removeItem(at: f.url)
        }
    }

    nonisolated private static func metered() async -> Bool {
        await withCheckedContinuation { done in
            let m = NWPathMonitor()
            m.pathUpdateHandler = { p in
                m.pathUpdateHandler = nil
                m.cancel()
                done.resume(returning: p.isExpensive || p.isConstrained)
            }
            m.start(queue: .global(qos: .utility))
        }
    }

    // MARK: what the pages ask for

    func file(_ path: String, in list: HouseGuideList) -> Data? {
        list.files.first { $0.path == path }.flatMap {
            OfflineCache.loadFile(Self.fileName($0.sha), kind: .kept, category: .house)
        }
    }

    /// Breaker names, answers and wires people added, as the page's own JSON. The last copy when home can't be reached.
    /// `quick`: a page that is just opening waits at most a second for home, then starts from the saved copy.
    func notes(quick: Bool = false) async throws -> String {
        let saved = OfflineCache.loadFile(Self.notesFile, kind: .kept, category: .house).map { String(decoding: $0, as: UTF8.self) }
        guard quick, let saved else {
            do { return try await freshNotes() } catch {
                guard let saved else { throw error }
                return saved
            }
        }
        let answer = Answer()
        Task { answer.text = try? await self.freshNotes(); answer.done = true }
        for _ in 0..<10 where !answer.done { try? await Task.sleep(for: .milliseconds(100)) }
        return answer.text ?? saved
    }

    @MainActor private final class Answer { var text: String?; var done = false }

    private func freshNotes() async throws -> String {
        let d = try await HubClient.shared.raw("GET", "/v1/house-guide/notes")
        guard let all = try JSONSerialization.jsonObject(with: d) as? [String: Any], let n = all["notes"] else {
            throw HubClient.HubError.unreachable
        }
        let out = try JSONSerialization.data(withJSONObject: n)
        OfflineCache.storeFile(out, name: Self.notesFile, kind: .kept, category: .house)
        return String(decoding: out, as: UTF8.self)
    }

    func change(_ method: String, _ item: String, _ body: String?) async throws {
        _ = try await HubClient.shared.raw(method, "/v1/house-guide/notes/\(item)", body: body.map { Data($0.utf8) })
    }
}

/// The guide's screen: its own pages, read from this phone.
struct HouseGuideView: View {
    var page = ""
    @State private var guide = HouseGuide.shared
    /// The version on screen. A newer one waits for a tap, so a page never changes under someone reading it.
    @State private var shown: HouseGuideList?

    var body: some View {
        Group {
            if let shown {
                // A link to another page while the guide is open (thomascreek://guide/fix) opens that page.
                GuideWeb(list: shown, page: page).id(shown.version + "#" + page).ignoresSafeArea(edges: .bottom)
            } else if let why = guide.failure {
                ContentUnavailableView {
                    Label("House guide", systemImage: "book.pages")
                } description: { Text(why) } actions: {
                    Button("Try again") { Task { await open() } }.buttonStyle(.borderedProminent)
                }
            } else {
                VStack(spacing: 12) {
                    ProgressView(value: guide.progress ?? 0).frame(maxWidth: 220)
                    Text("Saving the house guide on this phone").foregroundStyle(Theme.dim)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .background(Backdrop())
        .navigationTitle(guide.saved?.title ?? "House guide").navigationBarTitleDisplayMode(.inline)
        .toolbar {
            if let shown, let new = guide.saved, new.version != shown.version {
                Button("Show update") { self.shown = new }
            }
        }
        .task { await open() }
    }

    private func open() async {
        shown = shown ?? guide.saved
        await guide.sync()
        shown = shown ?? guide.saved
    }
}

private struct GuideWeb: UIViewRepresentable {
    static let scheme = "tcguide"
    let list: HouseGuideList
    let page: String

    func makeCoordinator() -> Coordinator { Coordinator(list) }

    func makeUIView(context: Context) -> WKWebView {
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .nonPersistent()
        cfg.setURLSchemeHandler(context.coordinator, forURLScheme: Self.scheme)
        cfg.userContentController.addScriptMessageHandler(context.coordinator, contentWorld: .page, name: "guide")
        cfg.userContentController.addUserScript(WKUserScript(source: Self.bridge, injectionTime: .atDocumentStart, forMainFrameOnly: true))
        let w = WKWebView(frame: .zero, configuration: cfg)
        w.navigationDelegate = context.coordinator
        w.isOpaque = false; w.backgroundColor = .clear
        let safe = page.filter { $0.isLetter || $0.isNumber || $0 == "-" }
        w.load(URLRequest(url: URL(string: "\(Self.scheme)://guide/index.html" + (safe.isEmpty ? "" : "#" + safe))!))
        return w
    }

    func updateUIView(_ w: WKWebView, context: Context) {}

    static func dismantleUIView(_ w: WKWebView, coordinator: Coordinator) {
        w.configuration.userContentController.removeAllScriptMessageHandlers()
    }

    /// The page keeps its notes at /api/db on its own site; here those calls go to the hub. No sign-out either.
    private static let bridge = """
    (() => {
      const real = window.fetch.bind(window);
      window.fetch = (url, o = {}) => {
        const p = String(url);
        if (!p.startsWith('/api/db')) return real(url, o);
        return window.webkit.messageHandlers.guide.postMessage({method: o.method || 'GET', item: p.slice(8), body: o.body || null})
          .then(t => new Response(t, {status: 200, headers: {'content-type': 'application/json'}}), () => new Response('', {status: 503}));
      };
      addEventListener('DOMContentLoaded', () => {
        const s = document.createElement('style'); s.textContent = 'footer form{display:none!important}'; document.head.append(s);
      });
    })();
    """

    @MainActor
    final class Coordinator: NSObject, WKURLSchemeHandler, WKNavigationDelegate, WKScriptMessageHandlerWithReply {
        private let list: HouseGuideList
        private var opened = false
        init(_ list: HouseGuideList) { self.list = list }

        func webView(_ webView: WKWebView, start task: any WKURLSchemeTask) {
            guard let url = task.request.url else { return }
            let path = url.path.isEmpty || url.path == "/" ? "index.html" : String(url.path.dropFirst())
            let data = HouseGuide.shared.file(path, in: list)
            let resp = HTTPURLResponse(url: url, statusCode: data == nil ? 404 : 200, httpVersion: "HTTP/1.1", headerFields: [
                "Content-Type": Self.type(path), "Content-Length": String(data?.count ?? 0), "Cache-Control": "no-store"])!
            task.didReceive(resp)
            task.didReceive(data ?? Data())
            task.didFinish()
        }

        func webView(_ webView: WKWebView, stop task: any WKURLSchemeTask) {}

        private static func type(_ path: String) -> String {
            switch (path as NSString).pathExtension {
            case "html": "text/html; charset=utf-8"
            case "js": "text/javascript; charset=utf-8"
            case "css": "text/css; charset=utf-8"
            case "json": "application/json"
            case "jpg": "image/jpeg"
            case "png": "image/png"
            case "webp": "image/webp"
            default: "application/octet-stream"
            }
        }

        /// The guide's own pages stay here; a manual, a phone number or any other link opens outside.
        func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction) async -> WKNavigationActionPolicy {
            guard let url = action.request.url else { return .cancel }
            if url.scheme == GuideWeb.scheme { return .allow }
            if action.navigationType == .linkActivated, ["https", "tel", "mailto"].contains(url.scheme ?? "") {
                await UIApplication.shared.open(url)
            }
            return .cancel
        }

        func userContentController(_ c: WKUserContentController, didReceive message: WKScriptMessage) async -> (Any?, String?) {
            guard message.frameInfo.isMainFrame, let m = message.body as? [String: Any], let method = m["method"] as? String else {
                return (nil, "bad call")
            }
            let item = (m["item"] as? String ?? "").trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            do {
                switch method {
                case "GET":
                    let first = !opened
                    opened = true
                    return (try await HouseGuide.shared.notes(quick: first), nil)
                case "PUT", "DELETE":
                    guard item.range(of: "^(answers|links|edits)/[A-Za-z0-9-]{1,64}$", options: .regularExpression) != nil else {
                        return (nil, "bad call")
                    }
                    try await HouseGuide.shared.change(method, item, m["body"] as? String)
                    return ("{}", nil)
                default: return (nil, "bad call")
                }
            } catch {
                return (nil, "not saved")
            }
        }
    }
}
