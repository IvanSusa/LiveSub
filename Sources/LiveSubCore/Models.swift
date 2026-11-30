import Foundation

public enum SpeakerTrack: String, Codable, Sendable, CaseIterable, Identifiable {
    case remote
    case local

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .remote: return "对方"
        case .local: return "我"
        }
    }

    public var systemImage: String {
        switch self {
        case .remote: return "speaker.wave.2.fill"
        case .local: return "mic.fill"
        }
    }
}

public enum TranslationLanguage: String, Codable, Sendable, CaseIterable, Identifiable {
    case zhHans = "zh-Hans"
    case zhHant = "zh-Hant"
    case en = "en"
    case ja = "ja"
    case ko = "ko"
    case fr = "fr"
    case de = "de"
    case es = "es"
    case ptBR = "pt-BR"
    case ru = "ru"
    case it = "it"
    case vi = "vi"
    case th = "th"
    case ar = "ar"
    case hi = "hi"

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .zhHans: return "简体中文"
        case .zhHant: return "繁體中文"
        case .en: return "English"
        case .ja: return "日本語"
        case .ko: return "한국어"
        case .fr: return "Français"
        case .de: return "Deutsch"
        case .es: return "Español"
        case .ptBR: return "Português"
        case .ru: return "Русский"
        case .it: return "Italiano"
        case .vi: return "Tiếng Việt"
        case .th: return "ไทย"
        case .ar: return "العربية"
        case .hi: return "हिन्दी"
        }
    }

    public var shortLabel: String {
        switch self {
        case .zhHans: return "中(简)"
        case .zhHant: return "中(繁)"
        case .en: return "EN"
        case .ja: return "日"
        case .ko: return "韩"
        case .fr: return "FR"
        case .de: return "DE"
        case .es: return "ES"
        case .ptBR: return "PT"
        case .ru: return "RU"
        case .it: return "IT"
        case .vi: return "VI"
        case .th: return "TH"
        case .ar: return "AR"
        case .hi: return "HI"
        }
    }

    /// BCP-47 locale code for `gemini-3.8-flash-tts` `speech_config.language`.
    public var ttsBCP47Code: String {
        switch self {
        case .zhHans: return "zh-CN"
        case .zhHant: return "zh-TW"
        case .en: return "en-US"
        case .ja: return "ja-JP"
        case .ko: return "ko-KR"
        case .fr: return "fr-FR"
        case .de: return "de-DE"
        case .es: return "es-ES"
        case .ptBR: return "pt-BR"
        case .ru: return "ru-RU"
        case .it: return "it-IT"
        case .vi: return "vi-VN"
        case .th: return "th-TH"
        case .ar: return "ar-XA"
        case .hi: return "hi-IN"
        }
    }

    /// 2-letter ISO-639-1 code for Qwen LiveTranslate / OpenAI Realtime / Doubao AST.
    public var isoShortCode: String {
        switch self {
        case .zhHans, .zhHant: return "zh"
        case .en: return "en"
        case .ja: return "ja"
        case .ko: return "ko"
        case .fr: return "fr"
        case .de: return "de"
        case .es: return "es"
        case .ptBR: return "pt"
        case .ru: return "ru"
        case .it: return "it"
        case .vi: return "vi"
        case .th: return "th"
        case .ar: return "ar"
        case .hi: return "hi"
        }
    }
}

public enum TranslationProviderID: String, Codable, Sendable, CaseIterable, Identifiable {
    case gemini = "gemini"
    case qwen = "qwen"
    case openai = "openai"
    case doubao = "doubao"
    case customRealtime = "custom_realtime"

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .gemini: return "Google Gemini Live Translate"
        case .qwen: return "阿里云百炼 · 通义千问 LiveTranslate"
        case .openai: return "OpenAI Realtime (gpt-realtime-translate)"
        case .doubao: return "火山引擎 · 豆包同声传译 2.0"
        case .customRealtime: return "自定义 OpenAI-Realtime 兼容接口"
        }
    }

    public var shortLabel: String {
        switch self {
        case .gemini: return "Gemini"
        case .qwen: return "千问 Qwen"
        case .openai: return "OpenAI"
        case .doubao: return "豆包 2.0"
        case .customRealtime: return "自定义"
        }
    }

    public var chinaDirectFriendly: Bool {
        switch self {
        case .qwen, .doubao, .customRealtime: return true
        case .gemini, .openai: return false
        }
    }

    public var supportsNativeVoiceClone: Bool {
        switch self {
        case .qwen, .doubao, .customRealtime: return true
        case .gemini, .openai: return false
        }
    }

    public var menuBadgeLabel: String {
        var parts = [displayName]
        if chinaDirectFriendly && self != .customRealtime {
            parts.append("国内直连")
        }
        if supportsNativeVoiceClone && self != .customRealtime {
            parts.append("自带实时克隆")
        }
        return parts.joined(separator: " · ")
    }

    public var providerDescription: String {
        switch self {
        case .gemini:
            return "70+ 语种超低延迟（~0.4s 原生语音），支持上下文压缩与断点续连，可搭配「Gemini 我的音色」复刻（需海外网络）。"
        case .qwen:
            return "国内北京节点直连（也支持新加坡），平均延迟 ~2.3s，原生自带免费实时声音复刻（once / always）与多说话人区分。"
        case .openai:
            return "OpenAI 原生语音同传（gpt-realtime-translate / gpt-realtime-2），支持自定义中转 WSS 地址。"
        case .doubao:
            return "火山引擎豆包同声传译 2.0（volc.service_type.10053），国内直连 + 跨语种同音色迁移，支持 s2s 语音+字幕或 s2t 纯字幕。"
        case .customRealtime:
            return "兼容 OpenAI Realtime 协议的任意模型或网关（如 ElevenLabs Realtime、Azure OpenAI、中转代理或未来新模型）。"
        }
    }
}

public struct ProviderCredentials: Sendable, Equatable {
    public var geminiAPIKey: String
    public var qwenAPIKey: String
    public var openaiAPIKey: String
    public var doubaoAppKey: String
    public var doubaoAccessKey: String
    public var customAPIKey: String

    public init(
        geminiAPIKey: String = "",
        qwenAPIKey: String = "",
        openaiAPIKey: String = "",
        doubaoAppKey: String = "",
        doubaoAccessKey: String = "",
        customAPIKey: String = ""
    ) {
        self.geminiAPIKey = geminiAPIKey
        self.qwenAPIKey = qwenAPIKey
        self.openaiAPIKey = openaiAPIKey
        self.doubaoAppKey = doubaoAppKey
        self.doubaoAccessKey = doubaoAccessKey
        self.customAPIKey = customAPIKey
    }

    public func hasCredentials(for provider: TranslationProviderID, config: LiveSubConfiguration) -> Bool {
        switch provider {
        case .gemini:
            return !geminiAPIKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        case .qwen:
            return !qwenAPIKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        case .openai:
            return !openaiAPIKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        case .doubao:
            return !doubaoAppKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                !doubaoAccessKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        case .customRealtime:
            return !config.customWSURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
                !customAPIKey.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
    }

    public func missingMessage(for provider: TranslationProviderID, config: LiveSubConfiguration) -> String? {
        guard !hasCredentials(for: provider, config: config) else { return nil }
        switch provider {
        case .gemini:
            return "尚未配置 Gemini API Key，请点击齿轮打开「设置 → 模型与 API」填入。"
        case .qwen:
            return "尚未配置阿里云百炼 DashScope API Key，请点击齿轮打开设置填入。"
        case .openai:
            return "尚未配置 OpenAI API Key，请点击齿轮打开设置填入。"
        case .doubao:
            return "尚未配置火山引擎 App Key 与 Access Key，请点击齿轮打开设置填入。"
        case .customRealtime:
            if config.customWSURL.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
                return "尚未配置自定义 Realtime WSS 地址与 API Key，请点击齿轮打开设置填入。"
            }
            return "尚未配置自定义 Realtime API Key，请点击齿轮打开设置填入。"
        }
    }
}

public enum SubtitleDisplayMode: String, Codable, Sendable, CaseIterable, Identifiable {
    case bilingualTranslationFirst
    case bilingualOriginalFirst
    case translationOnly

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .bilingualTranslationFirst: return "双语（译文优先）"
        case .bilingualOriginalFirst: return "双语（原文优先）"
        case .translationOnly: return "仅显示译文"
        }
    }
}

public enum AudioCaptureTarget: Equatable, Hashable, Codable, Sendable {
    case allSystemAudio
    case specificApp(bundleID: String, name: String)
    case audioInputDevice(uid: String, name: String)

    public var displayName: String {
        switch self {
        case .allSystemAudio:
            return "全部系统音频（自动排除本应用）"
        case .specificApp(_, let name):
            return name
        case .audioInputDevice(_, let name):
            return "输入设备：\(name)"
        }
    }
}

public struct RunningAudioApp: Identifiable, Hashable, Sendable {
    public let id: String
    public let pid: Int32
    public let audioObjectID: UInt32
    public let name: String
    public let bundleID: String
    public let isLikelyMeetingApp: Bool

    public init(
        pid: Int32,
        audioObjectID: UInt32,
        name: String,
        bundleID: String,
        isLikelyMeetingApp: Bool
    ) {
        self.id = bundleID.isEmpty ? "pid-\(pid)" : bundleID
        self.pid = pid
        self.audioObjectID = audioObjectID
        self.name = name
        self.bundleID = bundleID
        self.isLikelyMeetingApp = isLikelyMeetingApp
    }
}

public struct SubtitleSegment: Identifiable, Equatable, Codable, Sendable {
    public let id: UUID
    public let speaker: SpeakerTrack
    public var speakerID: String
    public var speakerLabel: String
    public var speakerColorIndex: Int
    public let timestamp: Date
    public var sourceLanguageCode: String?
    public let targetLanguageCode: String
    public var originalText: String
    public var translatedText: String
    public var isFinal: Bool

    public init(
        id: UUID = UUID(),
        speaker: SpeakerTrack,
        speakerID: String? = nil,
        speakerLabel: String? = nil,
        speakerColorIndex: Int? = nil,
        timestamp: Date = Date(),
        sourceLanguageCode: String? = nil,
        targetLanguageCode: String,
        originalText: String = "",
        translatedText: String = "",
        isFinal: Bool = false
    ) {
        self.id = id
        self.speaker = speaker
        self.speakerID = speakerID ?? speaker.rawValue
        self.speakerLabel = speakerLabel ?? speaker.displayName
        self.speakerColorIndex = speakerColorIndex ?? (speaker == .local ? -1 : 0)
        self.timestamp = timestamp
        self.sourceLanguageCode = sourceLanguageCode
        self.targetLanguageCode = targetLanguageCode
        self.originalText = originalText
        self.translatedText = translatedText
        self.isFinal = isFinal
    }

    public var hasVisibleText: Bool {
        !originalText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ||
        !translatedText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
}

public enum TrackConnectionState: Equatable, Sendable {
    case idle
    case connecting
    case live
    case reconnecting(attempt: Int, reason: String)
    case error(String)

    public var label: String {
        switch self {
        case .idle: return "未连接"
        case .connecting: return "连接中…"
        case .live: return "实时同传中"
        case .reconnecting(let attempt, _): return "重连中(\(attempt))…"
        case .error(let msg): return "异常: \(msg)"
        }
    }

    public var isActive: Bool {
        switch self {
        case .connecting, .live, .reconnecting: return true
        case .idle, .error: return false
        }
    }
}

public enum LocalTTSEngineMode: String, Codable, Sendable, CaseIterable, Identifiable {
    case geminiNative
    case geminiMyVoice
    case macOSSystem
    case localKokoro

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .geminiNative: return "当前同传模型原生语音（超低延迟 · 零额外费用）"
        case .geminiMyVoice: return "我的音色（Gemini 声音复刻 · 跨引擎可用）"
        case .macOSSystem: return "macOS 系统本地语音（~50ms 离线朗读）"
        case .localKokoro: return "本机 Kokoro-82M（Memo 插件 · 28种音色）"
        }
    }

    public var shortLabel: String {
        switch self {
        case .geminiNative: return "原生语音"
        case .geminiMyVoice: return "我的音色"
        case .macOSSystem: return "系统TTS"
        case .localKokoro: return "Kokoro"
        }
    }
}

public enum LocalTTSDuplexMode: String, Codable, Sendable, CaseIterable, Identifiable {
    case fullDuplexSmart
    case fullDuplexPure
    case halfDuplexMuteMic

    public var id: String { rawValue }

    public var displayName: String {
        switch self {
        case .fullDuplexSmart:
            return "智能轮流（推荐外放）：你说话时自动暂停播报、停顿后再播；播报中开口即打断"
        case .fullDuplexPure:
            return "纯全双工（仅限戴耳机或输出到虚拟声卡时使用）"
        case .halfDuplexMuteMic:
            return "半双工：播报期间不收音"
        }
    }
}

public struct LiveSubConfiguration: Codable, Sendable, Equatable {
    // Active simultaneous translation engine & per-provider non-secret parameters
    public var provider: TranslationProviderID
    public var geminiModel: String

    public var qwenModel: String
    public var qwenRegion: String
    public var qwenWorkspaceID: String
    public var qwenCustomWSURL: String
    public var qwenVoiceCloneMode: String
    public var qwenVoice: String

    public var openaiModel: String
    public var openaiWSURL: String
    public var openaiVoice: String

    public var doubaoResourceID: String
    public var doubaoWSURL: String
    public var doubaoMode: String

    public var customWSURL: String
    public var customModel: String
    public var customVoice: String
    public var customExtraHeadersJSON: String

    public var remoteEnabled: Bool
    public var localEnabled: Bool
    public var remoteTargetLanguage: TranslationLanguage
    public var localTargetLanguage: TranslationLanguage
    public var echoTargetLanguage: Bool
    public var playTranslatedAudio: Bool
    public var translatedAudioVolume: Double
    public var localTTSEnabled: Bool
    public var localTTSEngine: LocalTTSEngineMode
    public var localTTSOutputDeviceUID: String
    public var localTTSVolume: Double
    public var localTTSSpeechRate: Double
    public var localTTSVoiceID: String
    public var localKokoroVoiceID: String
    public var myVoiceID: String
    public var myVoiceName: String
    public var localTTSDuplexMode: LocalTTSDuplexMode
    public var muteMicWhileSpeakingTTS: Bool
    public var glossaryPrompt: String
    public var silenceGateEnabled: Bool
    public var silenceThresholdDB: Double
    public var enableRemoteDiarization: Bool
    public var speakerSensitivity: Double
    public var captureTarget: AudioCaptureTarget
    public var localInputDeviceUID: String
    public var displayMode: SubtitleDisplayMode
    public var fontSize: Double
    public var hudOpacity: Double
    public var maxVisibleSegments: Int
    public var hudLocked: Bool
    public var hudAlwaysOnTop: Bool

    public init(
        provider: TranslationProviderID = .gemini,
        geminiModel: String = GeminiLiveProtocol.defaultModel,
        qwenModel: String = "qwen3.8-livetranslate-flash-realtime",
        qwenRegion: String = "cn-beijing",
        qwenWorkspaceID: String = "",
        qwenCustomWSURL: String = "",
        qwenVoiceCloneMode: String = "once",
        qwenVoice: String = "Cherry",
        openaiModel: String = "gpt-realtime-translate",
        openaiWSURL: String = "wss://api.openai.com/v1/realtime",
        openaiVoice: String = "alloy",
        doubaoResourceID: String = "volc.service_type.10053",
        doubaoWSURL: String = "wss://openspeech.bytedance.com/api/v4/ast/v2/translate",
        doubaoMode: String = "s2s",
        customWSURL: String = "",
        customModel: String = "",
        customVoice: String = "",
        customExtraHeadersJSON: String = "",
        remoteEnabled: Bool = true,
        localEnabled: Bool = true,
        remoteTargetLanguage: TranslationLanguage = .zhHans,
        localTargetLanguage: TranslationLanguage = .en,
        echoTargetLanguage: Bool = false,
        playTranslatedAudio: Bool = false,
        translatedAudioVolume: Double = 0.65,
        localTTSEnabled: Bool = false,
        localTTSEngine: LocalTTSEngineMode = .geminiNative,
        localTTSOutputDeviceUID: String = "",
        localTTSVolume: Double = 0.90,
        localTTSSpeechRate: Double = 1.05,
        localTTSVoiceID: String = "com.apple.voice.compact.en-US.Samantha",
        localKokoroVoiceID: String = "af_heart",
        myVoiceID: String = "",
        myVoiceName: String = "",
        localTTSDuplexMode: LocalTTSDuplexMode = .fullDuplexSmart,
        muteMicWhileSpeakingTTS: Bool = false,
        glossaryPrompt: String = "",
        silenceGateEnabled: Bool = true,
        silenceThresholdDB: Double = -48.0,
        enableRemoteDiarization: Bool = true,
        speakerSensitivity: Double = 0.84,
        captureTarget: AudioCaptureTarget = .allSystemAudio,
        localInputDeviceUID: String = "",
        displayMode: SubtitleDisplayMode = .bilingualTranslationFirst,
        fontSize: Double = 18.0,
        hudOpacity: Double = 0.84,
        maxVisibleSegments: Int = 3,
        hudLocked: Bool = false,
        hudAlwaysOnTop: Bool = true
    ) {
        self.provider = provider
        self.geminiModel = geminiModel
        self.qwenModel = qwenModel
        self.qwenRegion = qwenRegion
        self.qwenWorkspaceID = qwenWorkspaceID
        self.qwenCustomWSURL = qwenCustomWSURL
        self.qwenVoiceCloneMode = qwenVoiceCloneMode
        self.qwenVoice = qwenVoice
        self.openaiModel = openaiModel
        self.openaiWSURL = openaiWSURL
        self.openaiVoice = openaiVoice
        self.doubaoResourceID = doubaoResourceID
        self.doubaoWSURL = doubaoWSURL
        self.doubaoMode = doubaoMode
        self.customWSURL = customWSURL
        self.customModel = customModel
        self.customVoice = customVoice
        self.customExtraHeadersJSON = customExtraHeadersJSON
        self.remoteEnabled = remoteEnabled
        self.localEnabled = localEnabled
        self.remoteTargetLanguage = remoteTargetLanguage
        self.localTargetLanguage = localTargetLanguage
        self.echoTargetLanguage = echoTargetLanguage
        self.playTranslatedAudio = playTranslatedAudio
        self.translatedAudioVolume = translatedAudioVolume
        self.localTTSEnabled = localTTSEnabled
        self.localTTSEngine = localTTSEngine
        self.localTTSOutputDeviceUID = localTTSOutputDeviceUID
        self.localTTSVolume = localTTSVolume
        self.localTTSSpeechRate = localTTSSpeechRate
        self.localTTSVoiceID = localTTSVoiceID
        self.localKokoroVoiceID = localKokoroVoiceID
        self.myVoiceID = myVoiceID
        self.myVoiceName = myVoiceName
        self.localTTSDuplexMode = localTTSDuplexMode
        self.muteMicWhileSpeakingTTS = muteMicWhileSpeakingTTS
        self.glossaryPrompt = glossaryPrompt
        self.silenceGateEnabled = silenceGateEnabled
        self.silenceThresholdDB = silenceThresholdDB
        self.enableRemoteDiarization = enableRemoteDiarization
        self.speakerSensitivity = speakerSensitivity
        self.captureTarget = captureTarget
        self.localInputDeviceUID = localInputDeviceUID
        self.displayMode = displayMode
        self.fontSize = fontSize
        self.hudOpacity = hudOpacity
        self.maxVisibleSegments = maxVisibleSegments
        self.hudLocked = hudLocked
        self.hudAlwaysOnTop = hudAlwaysOnTop
    }

    // Backwards-compatible decoding when upgrading from earlier saved UserDefaults
    private enum CodingKeys: String, CodingKey {
        case provider, geminiModel
        case qwenModel, qwenRegion, qwenWorkspaceID, qwenCustomWSURL, qwenVoiceCloneMode, qwenVoice
        case openaiModel, openaiWSURL, openaiVoice
        case doubaoResourceID, doubaoWSURL, doubaoMode
        case customWSURL, customModel, customVoice, customExtraHeadersJSON
        case remoteEnabled, localEnabled, remoteTargetLanguage, localTargetLanguage
        case echoTargetLanguage, playTranslatedAudio, translatedAudioVolume
        case localTTSEnabled, localTTSEngine, localTTSOutputDeviceUID, localTTSVolume
        case localTTSSpeechRate, localTTSVoiceID, localKokoroVoiceID, myVoiceID, myVoiceName, localTTSDuplexMode, muteMicWhileSpeakingTTS
        case glossaryPrompt, silenceGateEnabled, silenceThresholdDB
        case enableRemoteDiarization, speakerSensitivity
        case captureTarget, localInputDeviceUID, displayMode, fontSize, hudOpacity, maxVisibleSegments, hudLocked, hudAlwaysOnTop
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let d = LiveSubConfiguration()
        self.provider = try c.decodeIfPresent(TranslationProviderID.self, forKey: .provider) ?? d.provider
        self.geminiModel = try c.decodeIfPresent(String.self, forKey: .geminiModel) ?? d.geminiModel
        self.qwenModel = try c.decodeIfPresent(String.self, forKey: .qwenModel) ?? d.qwenModel
        self.qwenRegion = try c.decodeIfPresent(String.self, forKey: .qwenRegion) ?? d.qwenRegion
        self.qwenWorkspaceID = try c.decodeIfPresent(String.self, forKey: .qwenWorkspaceID) ?? d.qwenWorkspaceID
        self.qwenCustomWSURL = try c.decodeIfPresent(String.self, forKey: .qwenCustomWSURL) ?? d.qwenCustomWSURL
        self.qwenVoiceCloneMode = try c.decodeIfPresent(String.self, forKey: .qwenVoiceCloneMode) ?? d.qwenVoiceCloneMode
        self.qwenVoice = try c.decodeIfPresent(String.self, forKey: .qwenVoice) ?? d.qwenVoice
        self.openaiModel = try c.decodeIfPresent(String.self, forKey: .openaiModel) ?? d.openaiModel
        self.openaiWSURL = try c.decodeIfPresent(String.self, forKey: .openaiWSURL) ?? d.openaiWSURL
        self.openaiVoice = try c.decodeIfPresent(String.self, forKey: .openaiVoice) ?? d.openaiVoice
        self.doubaoResourceID = try c.decodeIfPresent(String.self, forKey: .doubaoResourceID) ?? d.doubaoResourceID
        self.doubaoWSURL = try c.decodeIfPresent(String.self, forKey: .doubaoWSURL) ?? d.doubaoWSURL
        self.doubaoMode = try c.decodeIfPresent(String.self, forKey: .doubaoMode) ?? d.doubaoMode
        self.customWSURL = try c.decodeIfPresent(String.self, forKey: .customWSURL) ?? d.customWSURL
        self.customModel = try c.decodeIfPresent(String.self, forKey: .customModel) ?? d.customModel
        self.customVoice = try c.decodeIfPresent(String.self, forKey: .customVoice) ?? d.customVoice
        self.customExtraHeadersJSON = try c.decodeIfPresent(String.self, forKey: .customExtraHeadersJSON) ?? d.customExtraHeadersJSON
        self.remoteEnabled = try c.decodeIfPresent(Bool.self, forKey: .remoteEnabled) ?? d.remoteEnabled
        self.localEnabled = try c.decodeIfPresent(Bool.self, forKey: .localEnabled) ?? d.localEnabled
        self.remoteTargetLanguage = try c.decodeIfPresent(TranslationLanguage.self, forKey: .remoteTargetLanguage) ?? d.remoteTargetLanguage
        self.localTargetLanguage = try c.decodeIfPresent(TranslationLanguage.self, forKey: .localTargetLanguage) ?? d.localTargetLanguage
        self.echoTargetLanguage = try c.decodeIfPresent(Bool.self, forKey: .echoTargetLanguage) ?? d.echoTargetLanguage
        self.playTranslatedAudio = try c.decodeIfPresent(Bool.self, forKey: .playTranslatedAudio) ?? d.playTranslatedAudio
        self.translatedAudioVolume = try c.decodeIfPresent(Double.self, forKey: .translatedAudioVolume) ?? d.translatedAudioVolume
        self.localTTSEnabled = try c.decodeIfPresent(Bool.self, forKey: .localTTSEnabled) ?? d.localTTSEnabled
        self.localTTSEngine = try c.decodeIfPresent(LocalTTSEngineMode.self, forKey: .localTTSEngine) ?? d.localTTSEngine
        self.localTTSOutputDeviceUID = try c.decodeIfPresent(String.self, forKey: .localTTSOutputDeviceUID) ?? d.localTTSOutputDeviceUID
        self.localTTSVolume = try c.decodeIfPresent(Double.self, forKey: .localTTSVolume) ?? d.localTTSVolume
        self.localTTSSpeechRate = try c.decodeIfPresent(Double.self, forKey: .localTTSSpeechRate) ?? d.localTTSSpeechRate
        self.localTTSVoiceID = try c.decodeIfPresent(String.self, forKey: .localTTSVoiceID) ?? d.localTTSVoiceID
        self.localKokoroVoiceID = try c.decodeIfPresent(String.self, forKey: .localKokoroVoiceID) ?? d.localKokoroVoiceID
        self.myVoiceID = try c.decodeIfPresent(String.self, forKey: .myVoiceID) ?? ""
        self.myVoiceName = try c.decodeIfPresent(String.self, forKey: .myVoiceName) ?? ""
        self.localTTSDuplexMode = try c.decodeIfPresent(LocalTTSDuplexMode.self, forKey: .localTTSDuplexMode) ?? .fullDuplexSmart
        self.muteMicWhileSpeakingTTS = (self.localTTSDuplexMode == .halfDuplexMuteMic)
        self.glossaryPrompt = try c.decodeIfPresent(String.self, forKey: .glossaryPrompt) ?? d.glossaryPrompt
        self.silenceGateEnabled = try c.decodeIfPresent(Bool.self, forKey: .silenceGateEnabled) ?? d.silenceGateEnabled
        self.silenceThresholdDB = try c.decodeIfPresent(Double.self, forKey: .silenceThresholdDB) ?? d.silenceThresholdDB
        self.enableRemoteDiarization = try c.decodeIfPresent(Bool.self, forKey: .enableRemoteDiarization) ?? d.enableRemoteDiarization
        self.speakerSensitivity = try c.decodeIfPresent(Double.self, forKey: .speakerSensitivity) ?? d.speakerSensitivity
        self.captureTarget = try c.decodeIfPresent(AudioCaptureTarget.self, forKey: .captureTarget) ?? d.captureTarget
        self.localInputDeviceUID = try c.decodeIfPresent(String.self, forKey: .localInputDeviceUID) ?? d.localInputDeviceUID
        self.displayMode = try c.decodeIfPresent(SubtitleDisplayMode.self, forKey: .displayMode) ?? d.displayMode
        self.fontSize = try c.decodeIfPresent(Double.self, forKey: .fontSize) ?? d.fontSize
        self.hudOpacity = try c.decodeIfPresent(Double.self, forKey: .hudOpacity) ?? d.hudOpacity
        self.maxVisibleSegments = try c.decodeIfPresent(Int.self, forKey: .maxVisibleSegments) ?? d.maxVisibleSegments
        self.hudLocked = try c.decodeIfPresent(Bool.self, forKey: .hudLocked) ?? d.hudLocked
        self.hudAlwaysOnTop = try c.decodeIfPresent(Bool.self, forKey: .hudAlwaysOnTop) ?? d.hudAlwaysOnTop
    }
}

public enum ConfigurationStore {
    private static let defaultsKey = "com.ivan.LiveSub.configuration.v1"

    public static func load() -> LiveSubConfiguration {
        guard let data = UserDefaults.standard.data(forKey: defaultsKey),
              let decoded = try? JSONDecoder().decode(LiveSubConfiguration.self, from: data) else {
            return LiveSubConfiguration()
        }
        return decoded
    }

    public static func save(_ config: LiveSubConfiguration) {
        if let encoded = try? JSONEncoder().encode(config) {
            UserDefaults.standard.set(encoded, forKey: defaultsKey)
        }
    }
}
