import Foundation

public enum GeminiLiveProtocol {
    public static let defaultModel = "gemini-3.5-live-translate-preview"

    public static func webSocketURL(apiKey: String) -> URL? {
        var components = URLComponents()
        components.scheme = "wss"
        components.host = "generativelanguage.googleapis.com"
        components.path = "/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
        components.queryItems = [
            URLQueryItem(name: "key", value: apiKey)
        ]
        return components.url
    }

    public static func makeSetupJSON(
        model: String = defaultModel,
        targetLanguageCode: String,
        echoTargetLanguage: Bool,
        systemInstruction: String?,
        resumptionHandle: String?,
        includeSessionManagement: Bool = true
    ) throws -> String {
        let modelPath = model.hasPrefix("models/") ? model : "models/\(model)"

        var setupPayload: [String: Any] = [
            "model": modelPath,
            "inputAudioTranscription": [String: Any](),
            "outputAudioTranscription": [String: Any](),
            "generationConfig": [
                "responseModalities": ["AUDIO"],
                "translationConfig": [
                    "targetLanguageCode": targetLanguageCode,
                    "echoTargetLanguage": echoTargetLanguage
                ]
            ]
        ]

        if let instruction = systemInstruction?.trimmingCharacters(in: .whitespacesAndNewlines),
           !instruction.isEmpty {
            setupPayload["systemInstruction"] = [
                "parts": [
                    ["text": instruction]
                ]
            ]
        }

        if includeSessionManagement {
            setupPayload["contextWindowCompression"] = [
                "slidingWindow": [String: Any]()
            ]
            if let handle = resumptionHandle, !handle.isEmpty {
                setupPayload["sessionResumption"] = ["handle": handle]
            } else {
                setupPayload["sessionResumption"] = [String: Any]()
            }
        }

        let root: [String: Any] = ["setup": setupPayload]
        let data = try JSONSerialization.data(withJSONObject: root, options: [])
        return String(decoding: data, as: UTF8.self)
    }

    public static func makeAudioChunkJSON(pcm16kMono: Data) throws -> String {
        let payload: [String: Any] = [
            "realtimeInput": [
                "audio": [
                    "data": pcm16kMono.base64EncodedString(),
                    "mimeType": "audio/pcm;rate=16000"
                ]
            ]
        ]
        let data = try JSONSerialization.data(withJSONObject: payload, options: [])
        return String(decoding: data, as: UTF8.self)
    }

    public static func decodeServerMessage(from data: Data) throws -> GeminiServerMessage {
        let decoder = JSONDecoder()
        return try decoder.decode(GeminiServerMessage.self, from: data)
    }
}

public struct GeminiServerMessage: Decodable, Sendable {
    public struct SetupComplete: Decodable, Sendable {}

    public struct Transcription: Decodable, Sendable {
        public let text: String?
        public let languageCode: String?
    }

    public struct InlineData: Decodable, Sendable {
        public let mimeType: String?
        public let data: String?
    }

    public struct Part: Decodable, Sendable {
        public let text: String?
        public let inlineData: InlineData?
    }

    public struct ModelTurn: Decodable, Sendable {
        public let parts: [Part]?
    }

    public struct ServerContent: Decodable, Sendable {
        public let modelTurn: ModelTurn?
        public let inputTranscription: Transcription?
        public let interimInputTranscription: Transcription?
        public let outputTranscription: Transcription?
        public let turnComplete: Bool?
        public let generationComplete: Bool?
        public let interrupted: Bool?
    }

    public struct SessionResumptionUpdate: Decodable, Sendable {
        public let newHandle: String?
        public let resumable: Bool?
    }

    public struct GoAway: Decodable, Sendable {
        public let timeLeft: String?
    }

    public let setupComplete: SetupComplete?
    public let serverContent: ServerContent?
    public let sessionResumptionUpdate: SessionResumptionUpdate?
    public let goAway: GoAway?
}
