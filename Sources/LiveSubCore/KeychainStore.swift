import Foundation
import Security

public enum KeychainSecretSlot: String, Sendable, CaseIterable {
    case geminiAPIKey = "gemini_api_key"
    case qwenAPIKey = "qwen_api_key"
    case openaiAPIKey = "openai_api_key"
    case doubaoAppKey = "doubao_app_key"
    case doubaoAccessKey = "doubao_access_key"
    case customAPIKey = "custom_realtime_api_key"

    public var envFallbacks: [String] {
        switch self {
        case .geminiAPIKey: return ["GEMINI_API_KEY", "GOOGLE_API_KEY"]
        case .qwenAPIKey: return ["DASHSCOPE_API_KEY"]
        case .openaiAPIKey: return ["OPENAI_API_KEY"]
        case .doubaoAppKey: return ["DOUBAO_APP_KEY"]
        case .doubaoAccessKey: return ["DOUBAO_ACCESS_KEY"]
        case .customAPIKey: return ["CUSTOM_REALTIME_API_KEY"]
        }
    }
}

public enum KeychainStore {
    private static let service = "com.ivan.LiveSub"

    public static func loadSecret(for slot: KeychainSecretSlot) -> String {
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: slot.rawValue,
            kSecReturnData as String: true,
            kSecMatchLimit as String: kSecMatchLimitOne
        ]

        var item: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &item)
        if status == errSecSuccess,
           let data = item as? Data,
           let value = String(data: data, encoding: .utf8),
           !value.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            return value.trimmingCharacters(in: .whitespacesAndNewlines)
        }

        for envKey in slot.envFallbacks {
            if let env = ProcessInfo.processInfo.environment[envKey]?
                .trimmingCharacters(in: .whitespacesAndNewlines),
               !env.isEmpty {
                return env
            }
        }
        return ""
    }

    @discardableResult
    public static func saveSecret(_ key: String, for slot: KeychainSecretSlot) -> Bool {
        let trimmed = key.trimmingCharacters(in: .whitespacesAndNewlines)
        let query: [String: Any] = [
            kSecClass as String: kSecClassGenericPassword,
            kSecAttrService as String: service,
            kSecAttrAccount as String: slot.rawValue
        ]

        SecItemDelete(query as CFDictionary)
        guard !trimmed.isEmpty, let data = trimmed.data(using: .utf8) else {
            return true
        }

        var addQuery = query
        addQuery[kSecValueData as String] = data
        addQuery[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        return SecItemAdd(addQuery as CFDictionary, nil) == errSecSuccess
    }

    public static func loadAllCredentials() -> ProviderCredentials {
        ProviderCredentials(
            geminiAPIKey: loadSecret(for: .geminiAPIKey),
            qwenAPIKey: loadSecret(for: .qwenAPIKey),
            openaiAPIKey: loadSecret(for: .openaiAPIKey),
            doubaoAppKey: loadSecret(for: .doubaoAppKey),
            doubaoAccessKey: loadSecret(for: .doubaoAccessKey),
            customAPIKey: loadSecret(for: .customAPIKey)
        )
    }

    // Backwards-compatible Gemini API Key accessors
    public static func loadAPIKey() -> String {
        loadSecret(for: .geminiAPIKey)
    }

    @discardableResult
    public static func saveAPIKey(_ key: String) -> Bool {
        saveSecret(key, for: .geminiAPIKey)
    }
}
