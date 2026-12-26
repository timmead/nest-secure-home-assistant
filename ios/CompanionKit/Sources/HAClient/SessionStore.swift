import Foundation

/// Where the one session is kept.
public protocol SessionStore: Sendable {
    func load() -> Session?
    func save(_ session: Session?) throws
}

#if canImport(Security)
import Security

public struct KeychainError: Error { public var status: OSStatus }

/// In this iPhone's Keychain. It is not in backups or iCloud: a new phone signs in again.
public struct KeychainSessionStore: SessionStore {
    private let service: String

    public init(service: String) { self.service = service }

    private var item: [CFString: Any] {
        [kSecClass: kSecClassGenericPassword, kSecAttrService: service, kSecAttrAccount: "session",
         kSecUseDataProtectionKeychain: true]
    }

    public func load() -> Session? {
        var found: CFTypeRef?
        let query = item.merging([kSecReturnData: true, kSecMatchLimit: kSecMatchLimitOne]) { $1 }
        guard SecItemCopyMatching(query as CFDictionary, &found) == errSecSuccess, let data = found as? Data else {
            return nil
        }
        return try? JSONDecoder().decode(Session.self, from: data)
    }

    public func save(_ session: Session?) throws {
        guard let session else {
            let status = SecItemDelete(item as CFDictionary)
            guard status == errSecSuccess || status == errSecItemNotFound else { throw KeychainError(status: status) }
            return
        }
        let values: [CFString: Any] = [
            kSecValueData: try JSONEncoder().encode(session),
            kSecAttrAccessible: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly,
        ]
        var status = SecItemUpdate(item as CFDictionary, values as CFDictionary)
        if status == errSecItemNotFound { status = SecItemAdd(item.merging(values) { $1 } as CFDictionary, nil) }
        guard status == errSecSuccess else { throw KeychainError(status: status) }
    }
}
#endif
