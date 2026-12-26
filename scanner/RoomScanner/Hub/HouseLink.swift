import CryptoKit
import Foundation
import Security

/// Sends scans straight to the Thomas Creek hub, signed in as this phone's Thomas Creek app.
///
/// The house app keeps its hub address, certificate pin, device id and device key in the shared App Group
/// (defaults suite and keychain access group). Room Scanner is in the same group, so it reads them and logs in
/// with the same device key (`/v1/auth/challenge` + `/v1/auth/token`): nothing to pair or approve. If the house
/// app isn't set up on this phone, `status` says so and the Share button stays as the fallback.
enum HouseLink {
    enum LinkError: LocalizedError {
        case notSetUp, unreachable, refused(String), http(Int, String)
        var errorDescription: String? {
            switch self {
            case .notSetUp: "Set up the Thomas Creek app on this phone first, then come back."
            case .unreachable: "Couldn't reach the hub. Check Wi-Fi (or the home VPN) and try again."
            case .refused(let m): m
            case .http(let code, let m): m.isEmpty ? "The hub answered \(code)." : m
            }
        }
    }

    // MARK: shared settings (written by the house app, see ios/Shared/AppSettings.swift and DeviceKeys.swift)

    static let groupID = Bundle.main.object(forInfoDictionaryKey: "AppGroup") as? String ?? ""
    private static var defaults: UserDefaults? { groupID.isEmpty ? nil : UserDefaults(suiteName: groupID) }
    static var hubLAN: String { defaults?.string(forKey: "hubLAN") ?? "" }
    static var hubRemote: String { defaults?.string(forKey: "hubRemote") ?? "" }
    static var hubPin: String { defaults?.string(forKey: "hubPin") ?? "" }
    static var deviceID: String? { defaults?.string(forKey: "hubDeviceID") }
    private static let deviceTag = "me.dlewis.thomascreek.device"

    /// True when the house app on this phone has joined the hub (its device id and key are readable here).
    static var isSetUp: Bool { deviceID != nil && !bases().isEmpty && deviceKey() != nil }

    static func bases() -> [URL] {
        var out: [URL] = []
        for raw in [hubLAN, hubRemote] {
            let t = raw.trimmingCharacters(in: .whitespacesAndNewlines)
            guard !t.isEmpty else { continue }
            let s = t.contains("://") ? t : "https://" + t
            if let u = URL(string: s), u.host != nil, !out.contains(u) { out.append(u) }
        }
        return out
    }

    private static func deviceKey() -> SecKey? {
        var q: [String: Any] = [kSecClass as String: kSecClassKey,
                                kSecAttrApplicationTag as String: Data(deviceTag.utf8),
                                kSecAttrKeyType as String: kSecAttrKeyTypeECSECPrimeRandom,
                                kSecReturnRef as String: true]
        if !groupID.isEmpty { q[kSecAttrAccessGroup as String] = groupID }
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let out else { return nil }
        return (out as! SecKey)
    }

    // MARK: session

    static let session: URLSession = {
        let c = URLSessionConfiguration.default
        c.timeoutIntervalForRequest = 60
        c.timeoutIntervalForResource = 3 * 3600
        c.waitsForConnectivity = false
        return URLSession(configuration: c, delegate: Pinning.shared, delegateQueue: nil)
    }()

    private static var token: (value: String, base: URL, until: Date)?

    /// A fresh bearer and the hub address that answered (home first, then the published address).
    static func signIn() async throws -> (String, URL) {
        if let t = token, t.until.timeIntervalSinceNow > 60 { return (t.value, t.base) }
        guard let id = deviceID, let key = deviceKey() else { throw LinkError.notSetUp }
        var lastError: Error = LinkError.unreachable
        for base in bases() {
            do {
                let n: [String: Any] = try await json("POST", base.appendingPathComponent("v1/auth/challenge"), ["device_id": id])
                guard let nonce = n["nonce"] as? String else { throw LinkError.refused("The hub didn't send a sign-in challenge.") }
                var err: Unmanaged<CFError>?
                guard let sig = SecKeyCreateSignature(key, .ecdsaSignatureMessageX962SHA256, Data(nonce.utf8) as CFData, &err) as Data? else {
                    throw LinkError.refused("Couldn't sign in with this phone's key. Open the Thomas Creek app once, then try again.")
                }
                let t: [String: Any] = try await json("POST", base.appendingPathComponent("v1/auth/token"),
                                                      ["device_id": id, "nonce": nonce, "signature": sig.base64EncodedString()])
                guard let access = t["access_token"] as? String else { throw LinkError.refused("The hub didn't sign this phone in.") }
                token = (access, base, Date().addingTimeInterval(10 * 60))
                return (access, base)
            } catch let e as URLError {
                lastError = e.code == .cancelled ? LinkError.refused("The hub's certificate didn't match. Open the Thomas Creek app at home once.") : LinkError.unreachable
                continue
            }
        }
        throw lastError
    }

    private static func json(_ method: String, _ url: URL, _ body: [String: Any]?, bearer: String? = nil) async throws -> [String: Any] {
        var r = URLRequest(url: url)
        r.httpMethod = method
        r.timeoutInterval = 15
        if let bearer { r.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization") }
        if let body {
            r.setValue("application/json", forHTTPHeaderField: "Content-Type")
            r.httpBody = try JSONSerialization.data(withJSONObject: body)
        }
        let (data, resp) = try await session.data(for: r)
        return try decode(data, resp)
    }

    private static func decode(_ data: Data, _ resp: URLResponse) throws -> [String: Any] {
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        let obj = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] ?? [:]
        guard (200..<300).contains(code) else {
            if code == 401 { token = nil }
            throw LinkError.http(code, obj["message"] as? String ?? "")
        }
        return obj
    }

    /// Authorized JSON call to the hub, signing in first.
    static func call(_ method: String, _ path: String, _ body: [String: Any]? = nil) async throws -> [String: Any] {
        let (bearer, base) = try await signIn()
        do {
            return try await json(method, base.appendingPathComponent(path), body, bearer: bearer)
        } catch LinkError.http(401, _) {
            let (b2, base2) = try await signIn()
            return try await json(method, base2.appendingPathComponent(path), body, bearer: b2)
        }
    }

    /// Uploads a package zip (`POST /v1/scans`). `progress` gets 0...1 on the main queue.
    static func upload(zip: URL, scanID: String, name: String, progress: @escaping (Double) -> Void) async throws -> HubScan {
        let (bearer, base) = try await signIn()
        var r = URLRequest(url: base.appendingPathComponent("v1/scans"))
        r.httpMethod = "POST"
        r.timeoutInterval = 600
        r.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization")
        r.setValue("application/zip", forHTTPHeaderField: "Content-Type")
        r.setValue(scanID, forHTTPHeaderField: "X-Scan-Id")
        // Header values must be ASCII; the hub falls back to the manifest's name.
        let asciiName = String(name.unicodeScalars.filter { $0.isASCII && $0.value >= 32 }.map(Character.init)).prefix(80)
        if !asciiName.isEmpty { r.setValue(String(asciiName), forHTTPHeaderField: "X-Scan-Name") }
        let watcher = UploadProgress(progress)
        let (data, resp) = try await session.upload(for: r, fromFile: zip, delegate: watcher)
        let obj = try decode(data, resp)
        guard let scan = HubScan(obj["scan"]) else { throw LinkError.refused("The hub took the scan but sent back something unexpected.") }
        return scan
    }

    static func scan(_ id: String) async throws -> HubScan {
        let obj = try await call("GET", "v1/scans/\(id)")
        guard let scan = HubScan(obj["scan"]) else { throw LinkError.refused("The hub doesn't know this scan any more.") }
        return scan
    }

    /// Names of the rooms already on the whole-house plan and their floors, so a rescan gets the same name and replaces the old one.
    static func roomNames() async throws -> [(name: String, floor: Int)] {
        let obj = try await call("GET", "v1/scans/house")
        let rooms = (obj["house"] as? [String: Any])?["rooms"] as? [[String: Any]] ?? []
        return rooms.compactMap { r in (r["name"] as? String).map { ($0, r["story"] as? Int ?? 0) } }
    }

    static func setDoors(_ id: String, links: [[String: Any]]) async throws -> HubScan {
        let obj = try await call("PUT", "v1/scans/\(id)/doors", ["links": links])
        guard let scan = HubScan(obj["scan"]) else { throw LinkError.refused("The hub didn't send the scan back.") }
        return scan
    }

    /// The floor plan drawing (SVG text), once the hub has converted the scan.
    static func planSVG(_ id: String) async throws -> String {
        let (bearer, base) = try await signIn()
        var r = URLRequest(url: base.appendingPathComponent("v1/scans/\(id)/plan.svg"))
        r.setValue("Bearer \(bearer)", forHTTPHeaderField: "Authorization")
        let (data, resp) = try await session.data(for: r)
        guard (resp as? HTTPURLResponse)?.statusCode == 200, let s = String(data: data, encoding: .utf8) else {
            throw LinkError.refused("The floor plan isn't ready yet.")
        }
        return s
    }
}

/// What the hub says about an uploaded scan (`Scan` in scanner/docs/upload-contract.md).
struct HubScan: Codable, Hashable {
    struct Door: Codable, Hashable { var id: String; var roomIndex: Int; var kind: String; var leadsTo: String?; var source: String? }
    struct Room: Codable, Hashable { var name: String; var story: Int; var areaM2: Double?; var stairs: Int; var doors: [Door] }
    var id: String
    var status: String
    var message: String?
    var rooms: [Room]
    var objectPhotos: Int
    var voiceNotes: Int

    init?(_ any: Any?) {
        guard let d = any as? [String: Any], let id = d["id"] as? String else { return nil }
        self.id = id
        status = d["status"] as? String ?? "converting"
        message = d["message"] as? String
        objectPhotos = d["object_photos"] as? Int ?? 0
        voiceNotes = d["voice_notes"] as? Int ?? 0
        rooms = (d["rooms"] as? [[String: Any]] ?? []).map { r in
            Room(name: r["name"] as? String ?? "Room", story: r["story"] as? Int ?? 0,
                 areaM2: r["area_m2"] as? Double, stairs: r["stairs"] as? Int ?? 0,
                 doors: (r["doors"] as? [[String: Any]] ?? []).compactMap { x in
                     guard let id = x["id"] as? String else { return nil }
                     return Door(id: id, roomIndex: x["room_index"] as? Int ?? 0, kind: x["kind"] as? String ?? "door",
                                 leadsTo: x["leads_to"] as? String, source: x["source"] as? String)
                 })
        }
    }
}

private final class UploadProgress: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    let report: (Double) -> Void
    init(_ report: @escaping (Double) -> Void) { self.report = report }
    func urlSession(_ session: URLSession, task: URLSessionTask, didSendBodyData bytesSent: Int64,
                    totalBytesSent: Int64, totalBytesExpectedToSend: Int64) {
        guard totalBytesExpectedToSend > 0 else { return }
        let f = Double(totalBytesSent) / Double(totalBytesExpectedToSend)
        DispatchQueue.main.async { self.report(f) }
    }
    // Per-task trust challenges go to the session delegate's pin check too.
    func urlSession(_ session: URLSession, task: URLSessionTask, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        let (d, c) = Pinning.evaluate(challenge)
        completionHandler(d, c)
    }
}

/// The same certificate rules as the house app (ios/Shared/HubClient.swift, HubPinning): the home address must
/// show the hub's own key (pin from its Bonjour record); the published address must chain to Let's Encrypt.
final class Pinning: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    static let shared = Pinning()

    func urlSession(_ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        let (d, c) = Self.evaluate(challenge)
        completionHandler(d, c)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didReceive challenge: URLAuthenticationChallenge,
                    completionHandler: @escaping (URLSession.AuthChallengeDisposition, URLCredential?) -> Void) {
        let (d, c) = Self.evaluate(challenge)
        completionHandler(d, c)
    }

    static let publishedRootPins: Set<String> = [
        "0b9fa5a59eed715c26c1020c711b4f6ec42d58b0015e14337a39dad301c5afc3", // ISRG Root X1
        "762195c225586ee6c0237456e2107dc54f1efc21f61a792ebd515913cce68332", // ISRG Root X2
        "b0292ae545978e0fbb98abbd94c861605e5b18bb32ed523f50d5b7b5c71d47bc", // ISRG Root YE
    ]

    static func evaluate(_ challenge: URLAuthenticationChallenge) -> (URLSession.AuthChallengeDisposition, URLCredential?) {
        guard challenge.protectionSpace.authenticationMethod == NSURLAuthenticationMethodServerTrust,
              let trust = challenge.protectionSpace.serverTrust else { return (.performDefaultHandling, nil) }
        let host = challenge.protectionSpace.host
        let lanHost = HouseLink.hubLAN.isEmpty ? nil : hostOf(HouseLink.hubLAN)
        let remoteHost = HouseLink.hubRemote.isEmpty ? nil : hostOf(HouseLink.hubRemote)
        guard let chain = SecTrustCopyCertificateChain(trust) as? [SecCertificate], let leaf = chain.first else {
            return (.cancelAuthenticationChallenge, nil)
        }
        if let remoteHost, host == remoteHost, host != lanHost {
            guard SecTrustEvaluateWithError(trust, nil),
                  chain.contains(where: { spkiSHA256($0).map(publishedRootPins.contains) ?? false }) else {
                return (.cancelAuthenticationChallenge, nil)
            }
            return (.useCredential, URLCredential(trust: trust))
        }
        let pin = HouseLink.hubPin.lowercased()
        guard !pin.isEmpty, host == lanHost, spkiSHA256(leaf) == pin else { return (.cancelAuthenticationChallenge, nil) }
        return (.useCredential, URLCredential(trust: trust))
    }

    static func hostOf(_ raw: String) -> String {
        URL(string: raw.contains("://") ? raw : "https://" + raw)?.host ?? raw
    }

    /// SHA-256 of the DER SubjectPublicKeyInfo (EC P-256/P-384, RSA 2048/4096), as the house app computes it.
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
        return SHA256.hash(data: Data(header) + raw).map { String(format: "%02x", $0) }.joined()
    }
}
