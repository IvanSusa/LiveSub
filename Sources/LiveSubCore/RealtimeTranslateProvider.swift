import Foundation

public typealias RealtimeTranslateEvent = GeminiLiveEvent

public struct RealtimeSessionOptions: Sendable {
    public let track: SpeakerTrack
    public let targetLanguage: TranslationLanguage
    public let echoTargetLanguage: Bool
    public let systemInstruction: String
    public let glossaryPrompt: String
    public let wantAudioOutput: Bool
    public let config: LiveSubConfiguration
    public let credentials: ProviderCredentials

    public init(
        track: SpeakerTrack,
        targetLanguage: TranslationLanguage,
        echoTargetLanguage: Bool,
        systemInstruction: String,
        glossaryPrompt: String,
        wantAudioOutput: Bool,
        config: LiveSubConfiguration,
        credentials: ProviderCredentials
    ) {
        self.track = track
        self.targetLanguage = targetLanguage
        self.echoTargetLanguage = echoTargetLanguage
        self.systemInstruction = systemInstruction
        self.glossaryPrompt = glossaryPrompt
        self.wantAudioOutput = wantAudioOutput
        self.config = config
        self.credentials = credentials
    }
}

/// Unified streaming interface for every simultaneous translation provider on macOS.
public protocol RealtimeTranslateClient: AnyObject, Sendable {
    func connect(options: RealtimeSessionOptions)
    func sendAudioChunk(_ pcm16kMono: Data)
    func disconnect()
}

extension GeminiLiveTranslateClient: RealtimeTranslateClient {
    public func connect(options: RealtimeSessionOptions) {
        let model = options.config.geminiModel.trimmingCharacters(in: .whitespacesAndNewlines)
        connect(options: GeminiSessionOptions(
            apiKey: options.credentials.geminiAPIKey.trimmingCharacters(in: .whitespacesAndNewlines),
            model: model.isEmpty ? GeminiLiveProtocol.defaultModel : model,
            targetLanguageCode: options.targetLanguage.rawValue,
            echoTargetLanguage: options.echoTargetLanguage,
            systemInstruction: options.systemInstruction
        ))
    }
}

public enum RealtimeTranslateProviderFactory {
    public static func makeClient(
        provider: TranslationProviderID,
        track: SpeakerTrack,
        onEvent: @escaping @Sendable (RealtimeTranslateEvent) -> Void
    ) -> any RealtimeTranslateClient {
        switch provider {
        case .gemini:
            return GeminiLiveTranslateClient(track: track, onEvent: onEvent)
        case .qwen:
            return QwenLiveTranslateClient(track: track, onEvent: onEvent)
        case .openai:
            return OpenAIRealtimeTranslateClient(provider: .openai, track: track, onEvent: onEvent)
        case .doubao:
            return DoubaoASTTranslateClient(track: track, onEvent: onEvent)
        case .customRealtime:
            return OpenAIRealtimeTranslateClient(provider: .customRealtime, track: track, onEvent: onEvent)
        }
    }

    public static func testConnection(
        config: LiveSubConfiguration,
        credentials: ProviderCredentials
    ) async -> Result<String, Error> {
        switch config.provider {
        case .gemini:
            let model = config.geminiModel.trimmingCharacters(in: .whitespacesAndNewlines)
            return await GeminiLiveTranslateClient.testConnection(
                apiKey: credentials.geminiAPIKey,
                model: model.isEmpty ? GeminiLiveProtocol.defaultModel : model,
                targetLanguageCode: config.remoteTargetLanguage.rawValue
            )
        case .qwen:
            return await QwenLiveTranslateClient.testConnection(config: config, credentials: credentials)
        case .openai:
            return await OpenAIRealtimeTranslateClient.testConnection(
                provider: .openai,
                config: config,
                credentials: credentials
            )
        case .doubao:
            return await DoubaoASTTranslateClient.testConnection(config: config, credentials: credentials)
        case .customRealtime:
            return await OpenAIRealtimeTranslateClient.testConnection(
                provider: .customRealtime,
                config: config,
                credentials: credentials
            )
        }
    }
}
