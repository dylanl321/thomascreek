import Foundation
import Security
import LocalAuthentication
import CryptoKit

/// This phone's identity with the hub: two P-256 keys that never leave the Secure Enclave.
/// - The device key signs login challenges (no user prompt), so the app and widgets can get a short-lived token.
/// - The secure key needs Face ID for every signature and confirms Secure-tier actions (garage, locks, ovens...).
/// Both live in the App Group's keychain access group so the widgets can use the device key too.
enum DeviceKeys {
    static let deviceTag = "me.dlewis.thomascreek.device"
    static let secureTag = "me.dlewis.thomascreek.secure"

    enum KeyError: LocalizedError {
        case create(String), missing, sign(String), cancelled
        /// iOS refuses the Face ID key for good (Face ID was reset or a face added): make a new one.
        case invalidated
        var errorDescription: String? {
            switch self {
            case .invalidated: "Face ID changed on this phone, so its key needs renewing at home."
            // The system's own text is a dump of the key and its attributes (#481): one plain sentence, with only
            // the short code kept for whoever reads a screenshot.
            case .create(let m): "Couldn't make this phone's security key\(DeviceKeys.shortCode(m)). Restart the phone and open the app again."
            case .missing: "This phone isn't set up with the hub yet."
            case .sign(let m): "Couldn't sign: \(m)"
            case .cancelled: "Cancelled."
            }
        }
    }

    /// " (code -34018)" when the system text carries a negative OSStatus, otherwise nothing.
    static func shortCode(_ text: String) -> String {
        guard let r = text.range(of: #"-\d{4,6}"#, options: .regularExpression) else { return "" }
        return " (code \(text[r]))"
    }

    // MARK: public keys for enrollment (X9.63 uncompressed point, base64)

    static func devicePublicKey() throws -> String { try publicKey(for: deviceKey()) }
    static func securePublicKey() throws -> String { try publicKey(for: secureKey(create: true)) }

    /// Signs the login challenge. No prompt. Throws `.missing` only when the key is gone for good (a new iPhone set
    /// up from the old one's backup brings the app's settings but never its Secure Enclave keys): the phone then
    /// has to join again. A keychain that can't be read right now throws `.sign`, and the key is kept.
    static func signChallenge(_ nonce: String) throws -> String {
        let (key, status) = lookup(deviceTag, context: nil)
        guard let key else {
            if status == errSecItemNotFound { throw KeyError.missing }
            throw KeyError.sign("this phone's key can't be read right now (code \(status))")
        }
        do { return try sign(Data(nonce.utf8), with: key, secure: true) }
        catch KeyError.invalidated { throw KeyError.missing }
    }

    /// Signs "<nonce>.<sha256 hex of body>" with the Face ID key. Shows the Face ID sheet with `reason`.
    /// Throws `.invalidated` when iOS no longer lets the key sign (see `renewSecureKey`).
    static func confirm(nonce: String, body: Data?, reason: String, context: LAContext? = nil) throws -> String {
        let digest = SHA256.hash(data: body ?? Data()).map { String(format: "%02x", $0) }.joined()
        let ctx = context ?? LAContext()
        if context == nil {
            ctx.localizedReason = reason
            ctx.localizedCancelTitle = "Cancel"
        }
        let key: SecKey
        do { key = try secureKey(create: false, context: ctx) }
        catch KeyError.missing { throw KeyError.invalidated }
        return try sign(Data("\(nonce).\(digest)".utf8), with: key, secure: true)
    }

    /// The Face ID key is made with `.biometryCurrentSet`: any change to the enrolled faces makes the Secure
    /// Enclave refuse it for good (CryptoTokenKit error -3, "policy invalid"). Apple's advice is to delete it and
    /// make a new one; the hub accepts the new public key from home (POST /v1/devices/me/secure-key).
    static func renewSecureKey() throws -> String {
        deleteKey(secureTag)
        return try securePublicKey()
    }

    static var hasSecureKey: Bool { (try? secureKey(create: false)) != nil }

    /// Forget both keys (the hub revoked this phone, or Dylan re-enrolls it).
    static func reset() {
        for tag in [deviceTag, secureTag] { deleteKey(tag) }
    }

    private static func deleteKey(_ tag: String) {
        var q: [String: Any] = [kSecClass as String: kSecClassKey,
                                kSecAttrApplicationTag as String: Data(tag.utf8)]
        if !AppSettings.groupID.isEmpty { q[kSecAttrAccessGroup as String] = AppSettings.groupID }
        SecItemDelete(q as CFDictionary)
    }

    // MARK: internals

    private static var useEnclave: Bool {
        #if targetEnvironment(simulator)
        false
        #else
        true
        #endif
    }

    private static func deviceKey() throws -> SecKey {
        if let k = find(deviceTag, context: nil) { return k }
        return try make(deviceTag, flags: [.privateKeyUsage])
    }

    private static func secureKey(create: Bool, context: LAContext? = nil) throws -> SecKey {
        if let k = find(secureTag, context: context) { return k }
        guard create else { throw KeyError.missing }
        return try make(secureTag, flags: [.privateKeyUsage, .biometryCurrentSet])
    }

    private static func find(_ tag: String, context: LAContext?) -> SecKey? { lookup(tag, context: context).key }

    private static func lookup(_ tag: String, context: LAContext?) -> (key: SecKey?, status: OSStatus) {
        var q: [String: Any] = [kSecClass as String: kSecClassKey,
                                kSecAttrApplicationTag as String: Data(tag.utf8),
                                kSecAttrKeyType as String: kSecAttrKeyTypeECSECPrimeRandom,
                                kSecReturnRef as String: true]
        if !AppSettings.groupID.isEmpty { q[kSecAttrAccessGroup as String] = AppSettings.groupID }
        if let context { q[kSecUseAuthenticationContext as String] = context }
        var out: CFTypeRef?
        let status = SecItemCopyMatching(q as CFDictionary, &out)
        guard status == errSecSuccess, let out else { return (nil, status) }
        return ((out as! SecKey), status)
    }

    private static func make(_ tag: String, flags: SecAccessControlCreateFlags) throws -> SecKey {
        var err: Unmanaged<CFError>?
        var f = flags
        if !useEnclave { f.remove(.privateKeyUsage) }
        guard let access = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly, f, &err) else {
            throw KeyError.create(err?.takeRetainedValue().localizedDescription ?? "access control")
        }
        var priv: [String: Any] = [kSecAttrIsPermanent as String: true,
                                   kSecAttrApplicationTag as String: Data(tag.utf8),
                                   kSecAttrAccessControl as String: access]
        if !AppSettings.groupID.isEmpty { priv[kSecAttrAccessGroup as String] = AppSettings.groupID }
        var attrs: [String: Any] = [kSecAttrKeyType as String: kSecAttrKeyTypeECSECPrimeRandom,
                                    kSecAttrKeySizeInBits as String: 256,
                                    kSecPrivateKeyAttrs as String: priv]
        if useEnclave { attrs[kSecAttrTokenID as String] = kSecAttrTokenIDSecureEnclave }
        guard let key = SecKeyCreateRandomKey(attrs as CFDictionary, &err) else {
            throw KeyError.create(err?.takeRetainedValue().localizedDescription ?? "unknown")
        }
        return key
    }

    /// CryptoTokenKit (TKError) codes meaning the key itself is unusable: -3 corruptedData (the Secure Enclave's
    /// "policy invalid" after a Face ID change), -6 objectNotFound, -7 tokenNotFound. -4 (cancelled) and -5
    /// (Face ID didn't match) are not: those keep the key.
    static func isInvalidated(_ e: NSError) -> Bool {
        e.domain == "CryptoTokenKit" && [-3, -6, -7].contains(e.code)
    }

    private static func publicKey(for key: SecKey) throws -> String {
        var err: Unmanaged<CFError>?
        guard let pub = SecKeyCopyPublicKey(key),
              let data = SecKeyCopyExternalRepresentation(pub, &err) as Data? else {
            throw KeyError.create(err?.takeRetainedValue().localizedDescription ?? "public key")
        }
        return data.base64EncodedString()
    }

    private static func sign(_ data: Data, with key: SecKey, secure: Bool = false) throws -> String {
        var err: Unmanaged<CFError>?
        guard let sig = SecKeyCreateSignature(key, .ecdsaSignatureMessageX962SHA256, data as CFData, &err) as Data? else {
            let e = err?.takeRetainedValue()
            if let e, CFErrorGetCode(e) == Int(errSecUserCanceled) || (e as Error as NSError).code == LAError.userCancel.rawValue {
                throw KeyError.cancelled
            }
            if secure, let e, isInvalidated(e as Error as NSError) { throw KeyError.invalidated }
            throw KeyError.sign(e?.localizedDescription ?? "unknown")
        }
        return sig.base64EncodedString()
    }
}

/// Small generic-password store in the shared access group (the hub's short-lived access token).
enum SharedKeychain {
    static func set(_ value: String?, for account: String) {
        var q: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                kSecAttrService as String: "thomascreek",
                                kSecAttrAccount as String: account]
        if !AppSettings.groupID.isEmpty { q[kSecAttrAccessGroup as String] = AppSettings.groupID }
        SecItemDelete(q as CFDictionary)
        guard let value else { return }
        q[kSecValueData as String] = Data(value.utf8)
        q[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        SecItemAdd(q as CFDictionary, nil)
    }

    static func get(_ account: String) -> String? {
        var q: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                kSecAttrService as String: "thomascreek",
                                kSecAttrAccount as String: account,
                                kSecReturnData as String: true]
        if !AppSettings.groupID.isEmpty { q[kSecAttrAccessGroup as String] = AppSettings.groupID }
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let d = out as? Data else { return nil }
        return String(data: d, encoding: .utf8)
    }
}
