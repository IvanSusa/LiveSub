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
        case .geminiNative: return "Gemini 原生实时语音（超低延迟 · 零额外费用）"
        case .geminiMyVoice: return "我的音色（Gemini 声音复刻 · 按句合成）"
        case .macOSSystem: return "macOS 系统本地语音（~50ms 离线朗读）"
        case .localKokoro: return "本机 Kokoro-82M（Memo 插件 · 28种音色）"
        }
    }

    public var shortLabel: String {
        switch self {
        case .geminiNative: return "Gemini原声"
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
