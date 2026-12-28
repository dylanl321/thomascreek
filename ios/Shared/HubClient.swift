import Foundation
import LocalAuthentication
import Security
import CryptoKit

/// The app's only connection to the house. Every request goes to the Thomas Creek Hub, which holds all
/// service secrets and checks this phone's permissions. The phone holds a Secure Enclave key and a
/// 15-minute access token, nothing else.
actor HubClient {
    static let shared = HubClient()

    static let decoder: JSONDecoder = { let d = JSONDecoder(); d.keyDecodingStrategy = .convertFromSnakeCase; return d }()
    static let encoder: JSONEncoder = { let e = JSONEncoder(); e.keyEncodingStrategy = .convertToSnakeCase; return e }()

    enum HubError: LocalizedError, Equatable {
        case notEnrolled, unreachable, cancelled
        /// The request reached home but no answer came back in time. It may still happen, so it isn't sent again.
        case noAnswer
        case forbidden(askParent: Bool, message: String?)
        case confirmRequired
        case server(Int, String)
        var errorDescription: String? {
            switch self {
            case .notEnrolled: "This phone isn't set up with the house yet. Open the app on home Wi-Fi."
            case .unreachable: "Can't reach home right now."
            case .cancelled: "Cancelled."
            case .noAnswer: "Home is slow to answer. It may still happen in a moment."
            case .forbidden(let ask, let m): m ?? (ask ? "Ask a parent for that." : "That isn't allowed from this phone.")
            case .confirmRequired: "That needs Face ID."
            case .server(_, let m): m
            }
        }
    }

    /// Set while Dylan previews the app as someone else ("View as"): every request carries it and the hub
    /// answers as that person, refusing anything that would change the house. Memory only, so it never
    /// survives the app closing.
    nonisolated(unsafe) static var viewAs: String?
    /// Told about every call's route, time in ms and status (0 = no answer). The app's metrics keep the failed and
    /// slow ones (App/Core/AppMetrics.swift); extensions leave it nil.
    nonisolated(unsafe) static var onCall: (@Sendable (String, Double, Int) -> Void)?

    private var lastGood: URL?
    /// When the home address was last checked while the app was using the published one.
    private var homeProbeAt: Date = .distantPast
    private var token: String? = SharedKeychain.get("access")
    private var tokenExpiry: Date = {
        let t = AppSettings.defaults.double(forKey: "accessExpiry"); return t > 0 ? Date(timeIntervalSince1970: t) : .distantPast
    }()

    private var session: URLSession { Self.session }

    /// Every connection to the hub checks its certificate against the pin learned on home Wi-Fi.
    nonisolated static let session: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.timeoutIntervalForRequest = 10
        c.waitsForConnectivity = false
        return URLSession(configuration: c, delegate: HubPinning.shared, delegateQueue: nil)
    }()

    /// For long-lived streams (SSE) and big downloads.
    nonisolated static let streamSession: URLSession = {
        let c = URLSessionConfiguration.default
        c.timeoutIntervalForRequest = 3600
        c.timeoutIntervalForResource = 7 * 24 * 3600
        return URLSession(configuration: c, delegate: HubPinning.shared, delegateQueue: nil)
    }()

    /// Hub base URLs to try: the one that answered last, then home, then the published address.
    /// A schemeless address is https. Plain http is kept only for a local-network host.
    func bases() -> [URL] {
        var out = [AppSettings.hubLAN, AppSettings.hubRemote].compactMap { HubAddress.url(from: $0) }
        if let g = lastGood, let i = out.firstIndex(of: g) { out.remove(at: i); out.insert(g, at: 0) }
        return out
    }

    func baseURL() -> URL? { lastGood ?? bases().first }

    /// The published (outside) address, or nil when none is set or it is the same as home.
    func remoteBase() -> URL? {
        guard let remote = HubAddress.url(from: AppSettings.hubRemote) else { return nil }
        if let local = HubAddress.url(from: AppSettings.hubLAN), remote == local { return nil }
        return remote
    }

    // MARK: auth

    private struct Nonce: Decodable { var nonce: String }
    private struct TokenReply: Decodable { var accessToken: String; var expiresAt: String? }

    /// The login in flight, shared by every call that finds the token expired at the same moment.
    private var refreshing: Task<String, Error>?

    /// Current access token, logging in again with the device key when it has expired. Calls that arrive while a
    /// login is under way wait for that one: the actor lets them in at each await, and each used to start its own
    /// challenge and token round trip (four at once when Home, the inbox and settings load side by side).
    func accessToken() async throws -> String {
        if let token, tokenExpiry.timeIntervalSinceNow > 30 { return token }
        if let refreshing { return try await refreshing.value }
        let login = Task { try await self.login() }
        refreshing = login
        defer { refreshing = nil }
        return try await login.value
    }

    private func login() async throws -> String {
        guard let id = AppSettings.deviceID else { throw HubError.notEnrolled }
        let n: Nonce = try await call("POST", "/v1/auth/challenge", body: ["device_id": id], auth: false)
        let sig: String
        do { sig = try DeviceKeys.signChallenge(n.nonce) }
        catch DeviceKeys.KeyError.missing {
            keyLost(id)
            throw HubError.notEnrolled
        }
        let t: TokenReply = try await call("POST", "/v1/auth/token",
                                           body: ["device_id": id, "nonce": n.nonce, "signature": sig], auth: false)
        token = t.accessToken
        tokenExpiry = t.expiresAt.flatMap(ISO.parse) ?? Date().addingTimeInterval(14 * 60)
        SharedKeychain.set(t.accessToken, for: "access")
        AppSettings.defaults.set(tokenExpiry.timeIntervalSince1970, forKey: "accessExpiry")
        return t.accessToken
    }

    /// The hub still knows this phone but the phone lost its key, so it can never sign in as that device again.
    /// Forget the old id and the app joins afresh (it used to say "Offline" for good). Only the app does this:
    /// a widget or Siri just fails, and the app sorts it out the next time it opens.
    private func keyLost(_ id: String) {
        signOut()
        guard !Bundle.main.bundlePath.hasSuffix(".appex"), AppSettings.deviceID == id else { return }
        AppSettings.deviceID = nil
        DeviceKeys.reset()
    }

    func signOut() {
        token = nil; tokenExpiry = .distantPast
        SharedKeychain.set(nil, for: "access")
    }

    /// A fresh nonce for a Face ID confirmation.
    func confirmNonce() async throws -> String {
        guard let id = AppSettings.deviceID else { throw HubError.notEnrolled }
        let n: Nonce = try await call("POST", "/v1/auth/challenge", body: ["device_id": id, "purpose": "confirm"], auth: true)
        return n.nonce
    }

    // MARK: requests

    /// JSON call. `confirm` is the Face ID prompt text for Secure-tier actions; nil means never prompt
    /// (widgets and Siri pass nil, so a secure action there fails with `.confirmRequired`).
    func call<T: Decodable>(_ method: String, _ path: String, query: [String: String] = [:], body: [String: Any]? = nil,
                            auth: Bool = true, confirm: String? = nil, requestID: String? = nil,
                            as: T.Type = T.self) async throws -> T {
        let data = try await raw(method, path, query: query, body: body.map { try JSONSerialization.data(withJSONObject: $0) },
                                 auth: auth, confirm: confirm, requestID: requestID)
        if T.self == Empty.self { return Empty() as! T }
        do { return try Self.decoder.decode(T.self, from: data) }
        catch { throw HubError.server(0, "The hub sent something this version of the app doesn't understand (\(path)).") }
    }

    /// GET a reply, saving a copy for offline use. When home can't be reached (or the service behind
    /// the hub is down), the saved copy is returned instead. `keep` files it with the copies that
    /// aren't trimmed (trips that are coming up).
    func get<T: Decodable>(_ path: String, _ query: [String: String] = [:], keep: Bool = false, as: T.Type = T.self,
                           timeout: TimeInterval? = nil) async throws -> T {
        try await fetch(path, query, keep: keep, as: T.self, timeout: timeout).value
    }

    /// Like `get`, and says whether the answer is a saved copy (and from when).
    /// A screen fell back to a saved copy because home didn't answer; the next answer clears the offline strip.
    private var showedSaved = false

    func fetch<T: Decodable>(_ path: String, _ query: [String: String] = [:], keep: Bool = false,
                             as: T.Type = T.self, timeout: TimeInterval? = nil) async throws -> (value: T, savedAt: Date?) {
        // A preview's answers belong to someone else: never save them over this phone's own copies.
        let cacheable = OfflineCache.cacheable(path) && Self.viewAs == nil
        let data: Data
        var savedAt: Date?
        do {
            data = try await raw("GET", path, query: query, timeout: timeout)
            if cacheable { OfflineCache.store(data, path: path, query: query, keep: keep) }
        } catch let e as HubError {
            switch e {
            case .unreachable, .server(500..., _):
                guard cacheable, let saved = OfflineCache.load(path: path, query: query) else { throw e }
                data = saved.data; savedAt = saved.savedAt
                if e == .unreachable { showedSaved = true; NotificationCenter.default.post(name: .hubUnreachable, object: nil) }
            default: throw e
            }
        }
        do { return (try Self.decoder.decode(T.self, from: data), savedAt) }
        catch { throw HubError.server(0, "The hub sent something this version of the app doesn't understand (\(path)).") }
    }

    /// The saved copy only, for showing something before the hub answers.
    static func saved<T: Decodable>(_ path: String, _ query: [String: String] = [:], as: T.Type = T.self) -> T? {
        OfflineCache.load(path: path, query: query).flatMap { try? decoder.decode(T.self, from: $0.data) }
    }

    func post<T: Decodable>(_ path: String, _ body: [String: Any] = [:], confirm: String? = nil, as: T.Type = T.self) async throws -> T {
        try await call("POST", path, body: body, confirm: confirm)
    }

    /// POST that only has to succeed.
    func send(_ path: String, _ body: [String: Any] = [:], confirm: String? = nil) async throws {
        let _: Empty = try await call("POST", path, body: body, confirm: confirm)
    }

    /// Run an action through the hub's policy check.
    @discardableResult
    func action(_ name: String, target: String? = nil, params: [String: Any] = [:], confirm: String? = nil,
                quick: Bool = false, requestID: String? = nil) async throws -> ActionReply {
        var body: [String: Any] = ["action": name, "params": params]
        if quick { body["quick"] = true }   // widget, Control Center, CarPlay or Watch on an unlocked device
        if let target { body["target"] = target }
        return try await call("POST", "/v1/actions", body: body, confirm: confirm, requestID: requestID ?? Self.newRequestID())
    }

    /// The same action for several devices in one request (a dollhouse preset, a lamp of several bulbs). Each
    /// item is a target and its params. An older hub answers 404, and the caller sends them one at a time.
    @discardableResult
    func actionBatch(_ name: String, items: [(target: String, params: [String: Any])], confirm: String? = nil,
                     requestID: String? = nil) async throws -> ActionReply {
        let body: [String: Any] = ["action": name, "items": items.map { ["target": $0.target, "params": $0.params] }]
        return try await call("POST", "/v1/actions/batch", body: body, confirm: confirm,
                              requestID: requestID ?? Self.newRequestID())
    }

    /// How long a read waits once home has taken the connection but not answered yet.
    static let slowReadTimeout: TimeInterval = 25

    /// One per tap. The hub runs a request id once, however many copies of it arrive.
    nonisolated static func newRequestID() -> String { UUID().uuidString.lowercased() }

    func raw(_ method: String, _ path: String, query: [String: String] = [:], body: Data? = nil,
             auth: Bool = true, confirm: String? = nil, retried: Bool = false, timeout: TimeInterval? = nil,
             fresh: Bool = false, requestID: String? = nil) async throws -> Data {
        // The hub's web-page sign-in only exists on the home address: the published address (NPM)
        // answers 404 for /v1/admin/*. Never send it there, even when the app last used it.
        let homeOnly = path.hasPrefix("/v1/admin/")
        let list = homeOnly ? Array(bases().filter { $0 != remoteBase() }) : bases()
        guard !list.isEmpty else { throw HubError.unreachable }
        var bearer: String?
        if auth { bearer = try await accessToken() }
        checkHomeAgain()
        var lastError: Error = HubError.unreachable
        for base in list {
            var req = request(base, method, path, query: query, body: body, bearer: bearer, confirmHeader: nil,
                              requestID: requestID)
            // A replaced alert must download the new snapshot, not the frame URLSession kept.
            if fresh { req.cachePolicy = .reloadIgnoringLocalCacheData }
            if let timeout { req.timeoutInterval = max(req.timeoutInterval, timeout) }
            let data: Data, resp: URLResponse
            // Slow calls (the assistant thinks for a while) use the long-lived session: the regular one
            // gives up after 10 s of silence whatever the request's own timeout says.
            var probe = ConnectProbe()
            var waitedLong = false
            let sent = Date()
            do {
                do { (data, resp) = try await (timeout == nil ? session : Self.streamSession).data(for: req, delegate: probe) }
                catch where method == "GET" && (error as? URLError)?.code == .timedOut && probe.connected
                            && req.timeoutInterval < Self.slowReadTimeout {
                    // Home took the connection but is slow to answer (a big list being built). It is home, so wait
                    // for it here: sending the read through the published address too only doubles the hub's work
                    // and fails the screen after both waits (the TV Movies tab, #481).
                    req.timeoutInterval = Self.slowReadTimeout
                    probe = ConnectProbe()
                    waitedLong = true
                    (data, resp) = try await Self.streamSession.data(for: req, delegate: probe)
                }
            } catch {
                if !(Task.isCancelled || (error as? URLError)?.code == .cancelled), path != "/v1/metrics" {
                    Self.onCall?(path, Date().timeIntervalSince(sent) * 1000, 0)
                }
                // A screen that went away cancels its request. That's not home being down, so it must not
                // turn on the offline strip or fall back to a saved copy.
                if Task.isCancelled || (error as? URLError)?.code == .cancelled { throw HubError.cancelled }
                // A change that may have reached the hub is never sent again by another road: it could happen
                // twice. Only a request that never got a connection moves on to the next address.
                if method != "GET", !Self.neverSent(error, probe) { throw HubError.noAnswer }
                // Home held the connection and still didn't answer: the published address leads to the same hub,
                // so don't wait a second time there. The caller falls back to its saved copy.
                if waitedLong { throw HubError.unreachable }
                lastError = HubError.unreachable; continue
            }
            lastGood = base
            if showedSaved {
                showedSaved = false
                NotificationCenter.default.post(name: .hubReachable, object: nil)
            }
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if path != "/v1/metrics", timeout == nil { Self.onCall?(path, Date().timeIntervalSince(sent) * 1000, code) }
            switch code {
            case 200..<300:
                return data
            case 401 where ["revoked", "unknown_device"].contains(Self.errorBody(data)?["error"] as? String ?? ""):
                await revoked()
                throw HubError.notEnrolled
            case 401 where auth && !retried:
                signOut()
                return try await raw(method, path, query: query, body: body, auth: auth, confirm: confirm, retried: true,
                                     timeout: timeout, requestID: requestID)
            case 428:
                guard let confirm else { throw HubError.confirmRequired }
                let nonce = (Self.errorBody(data)?["nonce"] as? String)
                return try await confirmed(base, method, path, query: query, body: body, bearer: bearer, nonce: nonce,
                                           reason: confirm, requestID: requestID)
            case 403:
                let j = Self.errorBody(data)
                throw HubError.forbidden(askParent: j?["ask_parent"] as? Bool ?? false, message: j?["message"] as? String)
            default:
                let j = Self.errorBody(data)
                throw HubError.server(code, (j?["message"] as? String) ?? (j?["error"] as? String) ?? "The hub answered \(code).")
            }
        }
        throw lastError
    }

    /// Sign the action with the Face ID key and send it again.
    private func confirmed(_ base: URL, _ method: String, _ path: String, query: [String: String], body: Data?,
                           bearer: String?, nonce: String?, reason: String, requestID: String? = nil) async throws -> Data {
        let n: String
        if let nonce { n = nonce } else { n = try await confirmNonce() }
        let sig: String
        do { sig = try DeviceKeys.confirm(nonce: n, body: body, reason: reason) }
        catch DeviceKeys.KeyError.cancelled { throw HubError.cancelled }
        catch DeviceKeys.KeyError.invalidated {
            // Face ID changed and iOS destroyed the key: make a new one, have the hub take it, then go on.
            let ctx = try await renewSecureKey(base, bearer: bearer, reason: reason)
            do { sig = try DeviceKeys.confirm(nonce: n, body: body, reason: reason, context: ctx) }
            catch DeviceKeys.KeyError.cancelled { throw HubError.cancelled }
        }
        let req = request(base, method, path, query: query, body: body, bearer: bearer, confirmHeader: "\(n).\(sig)",
                          requestID: requestID)
        let data: Data, resp: URLResponse
        do { (data, resp) = try await session.data(for: req) }
        catch {
            if (error as? URLError)?.code == .cancelled { throw HubError.cancelled }
            throw HubError.noAnswer
        }
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else {
            let j = Self.errorBody(data)
            if code == 403 { throw HubError.forbidden(askParent: false, message: j?["message"] as? String) }
            throw HubError.server(code, (j?["message"] as? String) ?? "The hub answered \(code).")
        }
        return data
    }

    /// One Face ID scan, a new Secure Enclave key, and the hub told about it (POST /v1/devices/me/secure-key, home
    /// only). Returns the scanned context so the action that needed it signs without a second prompt.
    private func renewSecureKey(_ base: URL, bearer: String?, reason: String) async throws -> LAContext {
        let ctx = LAContext()
        ctx.localizedCancelTitle = "Cancel"
        ctx.localizedReason = reason
        do {
            _ = try await ctx.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics,
                                             localizedReason: "Face ID changed on this phone. Scan once to renew its key.")
        } catch let e as LAError where [.userCancel, .appCancel, .systemCancel].contains(e.code) {
            throw HubError.cancelled
        } catch {
            throw HubError.server(0, "Couldn't check Face ID: \(error.localizedDescription)")
        }
        let pub: String
        do { pub = try DeviceKeys.renewSecureKey() }
        catch { throw HubError.server(0, error.localizedDescription) }
        let body = try JSONSerialization.data(withJSONObject: ["secure_public_key": pub])
        let nonce = try await confirmNonce()
        let sig: String
        do { sig = try DeviceKeys.confirm(nonce: nonce, body: body, reason: reason, context: ctx) }
        catch DeviceKeys.KeyError.cancelled { throw HubError.cancelled }
        let req = request(base, "POST", "/v1/devices/me/secure-key", query: [:], body: body, bearer: bearer,
                          confirmHeader: "\(nonce).\(sig)")
        let data: Data, resp: URLResponse
        do { (data, resp) = try await session.data(for: req) }
        catch { throw HubError.noAnswer }
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else {
            let m = Self.errorBody(data)?["message"] as? String
            throw HubError.server(code, m ?? "The hub didn't take this phone's new Face ID key (\(code)).")
        }
        return ctx
    }

    private func request(_ base: URL, _ method: String, _ path: String, query: [String: String], body: Data?,
                         bearer: String?, confirmHeader: String?, requestID: String? = nil) -> URLRequest {
        // A path may carry its own query ("snapshot.jpg?m=…"); appendingPathComponent would encode the "?".
        let parts = path.split(separator: "?", maxSplits: 1).map(String.init)
        var c = URLComponents(url: base.appendingPathComponent(parts[0]), resolvingAgainstBaseURL: false)!
        var items = parts.count > 1 ? (URLComponents(string: "?" + parts[1])?.queryItems ?? []) : []
        items += query.sorted { $0.key < $1.key }.map { URLQueryItem(name: $0.key, value: $0.value) }
        if !items.isEmpty { c.queryItems = items }
        var r = URLRequest(url: c.url!)
        r.httpMethod = method
        r.httpBody = body
        // A quick try at home first, then a longer wait for the published address. A change gets a little
        // longer at home: it isn't sent again elsewhere once it may have arrived.
        let atHome = base == HubAddress.url(from: AppSettings.hubLAN) && bases().count > 1
        r.timeoutInterval = atHome ? (method == "GET" ? 3 : 5) : 10
        if let requestID {
            r.setValue(requestID, forHTTPHeaderField: "X-TC-Request-Id")
            // A slow light may be answered 202 "accepted"; the outcome then arrives over the event stream.
            r.setValue("202", forHTTPHeaderField: "X-TC-Accept")
        }
        if body != nil { r.setValue("application/json", forHTTPHeaderField: "Content-Type") }
        if let bearer { r.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization") }
        if let confirmHeader { r.setValue(confirmHeader, forHTTPHeaderField: "X-TC-Confirm") }
        if let v = Self.viewAs { r.setValue(v, forHTTPHeaderField: "X-TC-View-As") }
        r.setValue(Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String, forHTTPHeaderField: "X-TC-App")
        return r
    }

    /// Errors that mean the request never left the phone, so another address may safely get it. A timeout counts
    /// only when no connection was ever made (nothing could have been sent).
    nonisolated static func neverSent(_ error: Error, _ probe: ConnectProbe) -> Bool {
        guard let code = (error as? URLError)?.code else { return false }
        switch code {
        case .cannotFindHost, .cannotConnectToHost, .dnsLookupFailed, .notConnectedToInternet, .secureConnectionFailed,
             .serverCertificateUntrusted, .serverCertificateHasBadDate, .serverCertificateNotYetValid,
             .serverCertificateHasUnknownRoot, .clientCertificateRejected, .appTransportSecurityRequiresSecureConnection,
             .internationalRoamingOff, .dataNotAllowed, .callIsActive:
            return true
        case .timedOut:
            return !probe.connected
        default:
            return false
        }
    }

    /// Using the published address but home might be back (the phone came home, or home Wi-Fi blipped): check the
    /// home address quietly every 20 s and switch back as soon as it answers, so home is never left on the slow road.
    private func checkHomeAgain() {
        guard let remote = remoteBase(), lastGood == remote, -homeProbeAt.timeIntervalSinceNow > 20,
              let home = bases().first(where: { $0 != remote }) else { return }
        homeProbeAt = .now
        Task { await probeHome(home) }
    }

    func probeHome(_ home: URL) async {
        var r = URLRequest(url: home.appendingPathComponent("/v1/ping"))
        r.timeoutInterval = 1.5
        guard let (_, resp) = try? await session.data(for: r), (resp as? HTTPURLResponse)?.statusCode == 200,
              lastGood != home else { return }
        lastGood = home
        NotificationCenter.default.post(name: .hubBackHome, object: nil)
    }

    /// An authorized request for streaming endpoints (SSE) and images.
    func authorizedRequest(_ path: String, query: [String: String] = [:]) async throws -> URLRequest {
        guard let base = baseURL() else { throw HubError.unreachable }
        let t = try await accessToken()
        var r = request(base, "GET", path, query: query, body: nil, bearer: t, confirmHeader: nil)
        r.timeoutInterval = .infinity
        return r
    }

    /// Absolute URL for a hub-relative asset path ("/v1/assets/...") or a full URL as given.
    func resolve(_ s: String) -> URL? {
        if s.hasPrefix("http") { return URL(string: s) }
        // The web page (/admin) only opens on the home address, never the published one.
        let base = s.hasPrefix("/admin") ? bases().first { $0 != remoteBase() } : baseURL()
        guard let base else { return nil }
        return URL(string: s, relativeTo: base)?.absoluteURL
    }

    private func revoked() async {
        signOut()
        OfflineCache.wipeAll()
        AppSettings.deviceID = nil
        DeviceKeys.reset()
    }

    static func errorBody(_ data: Data) -> [String: Any]? {
        try? JSONSerialization.jsonObject(with: data) as? [String: Any]
    }
}

extension Notification.Name {
    /// A screen fell back to a saved copy because home didn't answer.
    static let hubUnreachable = Notification.Name("hubUnreachable")
    /// Home answered again after a screen had fallen back to a saved copy.
    static let hubReachable = Notification.Name("hubReachable")
}

/// For calls whose reply body doesn't matter.
struct Empty: Codable {}

/// Certificate pinning for the hub's self-signed certificate. The pin (hex SHA-256 of the certificate's
/// SubjectPublicKeyInfo) comes from the hub's Bonjour record, read on home Wi-Fi at enrollment.
final class HubPinning: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    static let shared = HubPinning()

    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        let (d, c) = Self.evaluate(challenge)
        completionHandler(d, c)
    }

    /// Streaming tasks (`bytes(for:)`, downloads) get the server-trust challenge at task level.
    func urlSession(_ session: URLSession, task: URLSessionTask, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        let (d, c) = Self.evaluate(challenge)
        completionHandler(d, c)
    }

    /// Shared with the web views (camera player, lights pages).
    static func evaluate(_ challenge: URLAuthenticationChallenge) -> (URLSession.AuthChallengeDisposition, URLCredential?) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              let trust = challenge.protectionSpace.serverTrust else { return (.performDefaultHandling, nil) }
        var pin = AppSettings.hubPin
        let host = challenge.protectionSpace.host
        if pin.isEmpty, !AppSettings.trustFirstCertFrom.isEmpty, host == AppSettings.trustFirstCertFrom,
           let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate], let leaf = chain.first, let fp = spkiSHA256(leaf) {
            // Typed-in address on home Wi-Fi: pin the first certificate it shows.
            AppSettings.hubPin = fp; AppSettings.trustFirstCertFrom = ""; pin = fp
        }
        if isPublished(host) { return evaluatePublished(trust) }
        guard !pin.isEmpty, isHub(host) else { return (.performDefaultHandling, nil) }
        guard let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate], let leaf = chain.first,
              let fp = spkiSHA256(leaf), fp == pin.lowercased() else {
            return (.cancelAuthenticationChallenge, nil)
        }
        return (.useCredential, URLCredential(trust: trust))
    }

    /// The published address (through the reverse proxy) shows a public Let's Encrypt certificate, not the
    /// hub's own key. Accept it only if iOS trusts it for this host AND the chain runs through one of
    /// Let's Encrypt's roots, so a certificate from any other authority is refused. The host itself came
    /// from the hub over the pinned home connection (`/v1/me` remote_url).
    static let publishedRootPins: Set<String> = [
        "0b9fa5a59eed715c26c1020c711b4f6ec42d58b0015e14337a39dad301c5afc3", // ISRG Root X1 (RSA 4096)
        "762195c225586ee6c0237456e2107dc54f1efc21f61a792ebd515913cce68332", // ISRG Root X2 (P-384)
        "b0292ae545978e0fbb98abbd94c861605e5b18bb32ed523f50d5b7b5c71d47bc", // ISRG Root YE (P-384)
    ]

    private static func isPublished(_ host: String) -> Bool {
        guard let remote = HubAddress.url(from: AppSettings.hubRemote)?.host, remote == host else { return false }
        // If the same name were also the home address, keep the hub's own pin.
        return HubAddress.url(from: AppSettings.hubLAN)?.host != host
    }

    private static func evaluatePublished(_ trust: SecTrust) -> (URLSession.AuthChallengeDisposition, URLCredential?) {
        guard SecTrustEvaluateWithError(trust, nil),
              let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate],
              chain.contains(where: { spkiSHA256($0).map(publishedRootPins.contains) ?? false }) else {
            return (.cancelAuthenticationChallenge, nil)
        }
        return (.useCredential, URLCredential(trust: trust))
    }

    private static func isHub(_ host: String) -> Bool {
        [AppSettings.hubLAN, AppSettings.hubRemote].compactMap { HubAddress.url(from: $0)?.host }.contains(host)
    }

    /// SHA-256 of the DER SubjectPublicKeyInfo (EC P-256/P-384 and RSA 2048/4096 headers).
    static func spkiSHA256(_ cert: SecCertificate) -> String? {
        guard let key = SecCertificateCopyKey(cert),
              let raw = SecKeyCopyExternalRepresentation(key, nil) as Data?,
              let attrs = SecKeyCopyAttributes(key) as? [String: Any] else { return nil }
        let type = attrs[kSecAttrKeyType as String] as? String
        let bits = attrs[kSecAttrKeySizeInBits as String] as? Int ?? 0
        let header: [UInt8]
        if type == (kSecAttrKeyTypeECSECPrimeRandom as String) {
            switch bits {
            case 256: header = [0x30, 0x59, 0x30, 0x13, 0x06, 0x07, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01, 0x06, 0x08, 0x2a,
                                0x86, 0x48, 0xce, 0x3d, 0x03, 0x01, 0x07, 0x03, 0x42, 0x00]
            case 384: header = [0x30, 0x76, 0x30, 0x10, 0x06, 0x07, 0x2a, 0x86, 0x48, 0xce, 0x3d, 0x02, 0x01, 0x06, 0x05, 0x2b,
                                0x81, 0x04, 0x00, 0x22, 0x03, 0x62, 0x00]
            default: return nil
            }
        } else if type == (kSecAttrKeyTypeRSA as String) {
            switch bits {
            case 2048: header = [0x30, 0x82, 0x01, 0x22, 0x30, 0x0d, 0x06, 0x09, 0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01,
                                 0x01, 0x05, 0x00, 0x03, 0x82, 0x01, 0x0f, 0x00]
            case 4096: header = [0x30, 0x82, 0x02, 0x22, 0x30, 0x0d, 0x06, 0x09, 0x2a, 0x86, 0x48, 0x86, 0xf7, 0x0d, 0x01, 0x01,
                                 0x01, 0x05, 0x00, 0x03, 0x82, 0x02, 0x0f, 0x00]
            default: return nil
            }
        } else { return nil }
        let digest = SHA256.hash(data: Data(header) + raw)
        return digest.map { String(format: "%02x", $0) }.joined()
    }
}


/// Tells whether a request that failed ever got a connection (and so might have been delivered).
final class ConnectProbe: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    private let lock = NSLock()
    private var _connected = false
    var connected: Bool { lock.lock(); defer { lock.unlock() }; return _connected }

    func urlSession(_ session: URLSession, task: URLSessionTask, didFinishCollecting metrics: URLSessionTaskMetrics) {
        let made = metrics.transactionMetrics.contains { $0.connectEndDate != nil || $0.isReusedConnection }
        lock.lock(); _connected = made; lock.unlock()
    }
}

extension Notification.Name {
    /// The home address answers again after the app had moved to the published one.
    static let hubBackHome = Notification.Name("tc.hubBackHome")
}
