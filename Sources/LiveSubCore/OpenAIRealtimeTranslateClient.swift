import Foundation

/// Protocol helpers for OpenAI Realtime API (`gpt-realtime-translate` / `gpt-realtime-2`)
/// and generic OpenAI-Realtime-compatible endpoints (ElevenLabs Realtime, Azure OpenAI, custom relays).
public enum OpenAIRealtimeProtocol {
    public static let defaultURL = "wss://api.openai.com/v1/realtime"
    public static let defaultModel = "gpt-realtime-translate"

    public static func webSocketURL(baseURL: String, model: String) -> URL? {
        let trimmedBase = baseURL.trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedBase = trimmedBase.isEmpty ? defaultURL : trimmedBase
        let trimmedModel = model.trimmingCharacters(in: .whitespacesAndNewlines)

        if trimmedModel.isEmpty || resolvedBase.contains("model=") {
            return URL(string: resolvedBase)
        }
        var comps = URLComponents(string: resolvedBase)
        var items = comps?.queryItems ?? []
        items.append(URLQueryItem(name: "model", value: trimmedModel))
        comps?.queryItems = items
        return comps?.url
    }

    public static func parseExtraHeadersJSON(_ raw: String) -> [String: String] {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty,
              let data = trimmed.data(using: .utf8),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            return [:]
        }
        var result: [String: String] = [:]
        for (k, v) in obj {
            result[k] = String(describing: v)
        }
        return result
    }

    public static func makeSessionUpdateJSON(
        model: String,
        targetLanguage: TranslationLanguage,
        wantAudio: Bool,
        voice: String,
        systemInstruction: String
    ) throws -> String {
        let trimmedVoice = voice.trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedVoice = trimmedVoice.isEmpty ? "alloy" : trimmedVoice
        let isDedicatedTranslate = model.lowercased().contains("translate")

        var session: [String: Any]
        if isDedicatedTranslate {
            session = [
                "audio": [
                    "input": [
                        "transcription": ["model": "gpt-realtime-whisper"]
                    ],
                    "output": [
                        "language": targetLanguage.isoShortCode,
                        "voice": resolvedVoice
                    ]
                ]
            ]
            let trimmedInst = systemInstruction.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmedInst.isEmpty {
                session["instructions"] = trimmedInst
            }
        } else {
            var interpreterPrompt =
                "You are a strict real-time simultaneous interpreter. " +
                "Translate every incoming utterance directly into natural, concise \(targetLanguage.displayName) " +
                "(\(targetLanguage.rawValue)). Do NOT reply, do NOT converse, do NOT add commentary."
            let trimmedInst = systemInstruction.trimmingCharacters(in: .whitespacesAndNewlines)
            if !trimmedInst.isEmpty {
                interpreterPrompt += "\n\(trimmedInst)"
            }
            session = [
                "modalities": wantAudio ? ["text", "audio"] : ["text"],
                "instructions": interpreterPrompt,
                "voice": resolvedVoice,
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "input_audio_transcription": ["model": "whisper-1"],
                "turn_detection": ["type": "server_vad", "silence_duration_ms": 500]
            ]
        }

        let payload: [String: Any] = [
            "event_id": "evt_\(UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(12))",
            "type": "session.update",
            "session": session
        ]
        let data = try JSONSerialization.data(withJSONObject: payload, options: [])
        return String(decoding: data, as: UTF8.self)
    }

    /// Upsamples 16 kHz Int16 mono PCM to 24 kHz Int16 mono PCM (OpenAI Realtime's native PCM16 rate).
    public static func upsample16kTo24kInt16(_ pcm16k: Data) -> Data {
        let srcCount = pcm16k.count / 2
        guard srcCount > 0 else { return Data() }
        let dstCount = (srcCount * 3) / 2
        guard dstCount > 0 else { return Data() }

        var out = Data(count: dstCount * 2)
        pcm16k.withUnsafeBytes { rawSrc in
            let src = rawSrc.bindMemory(to: Int16.self)
            out.withUnsafeMutableBytes { rawDst in
                let dst = rawDst.bindMemory(to: Int16.self)
                let scale = Double(srcCount - 1) / Double(max(1, dstCount - 1))
                for i in 0..<dstCount {
                    let pos = Double(i) * scale
                    let lo = Int(pos)
                    let hi = min(srcCount - 1, lo + 1)
                    let frac = pos - Double(lo)
                    let sample = Double(src[lo]) * (1.0 - frac) + Double(src[hi]) * frac
                    dst[i] = Int16(clamping: Int(sample.rounded()))
                }
            }
        }
        return out
    }

    public static func makeAudioAppendJSON(pcm16kMono: Data) throws -> String {
        let pcm24k = upsample16kTo24kInt16(pcm16kMono)
        let payload: [String: Any] = [
            "event_id": "aud_\(UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(10))",
            "type": "input_audio_buffer.append",
            "audio": pcm24k.base64EncodedString()
        ]
        let data = try JSONSerialization.data(withJSONObject: payload, options: [])
        return String(decoding: data, as: UTF8.self)
    }

    public static func parseServerEvent(from data: Data, label: String) -> [RealtimeTranslateEvent] {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let etype = obj["type"] as? String else {
            return []
        }

        switch etype {
        case "conversation.item.input_audio_transcription.delta",
             "conversation.item.input_audio_transcription.completed":
            let text = (obj["delta"] as? String) ?? (obj["transcript"] as? String) ?? ""
            guard !text.isEmpty else { return [] }
            let isInterim = etype != "conversation.item.input_audio_transcription.completed"
            return [.inputTranscript(text: text, languageCode: nil, isInterim: isInterim)]

        case "response.output_audio_transcript.delta",
             "response.audio_transcript.delta",
             "response.output_text.delta",
             "response.text.delta":
            let delta = (obj["delta"] as? String) ?? ""
            guard !delta.isEmpty else { return [] }
            return [.outputTranscript(text: delta, languageCode: nil)]

        case "response.output_audio.delta",
             "response.audio.delta":
            guard let b64 = obj["delta"] as? String,
                  let pcm = Data(base64Encoded: b64),
                  !pcm.isEmpty else { return [] }
            return [.translatedAudioPCM24k(pcm)]

        case "response.done":
            return [.turnComplete]

        case "input_audio_buffer.speech_started":
            return [.interrupted]

        case "error":
            let msg: String
            if let errObj = obj["error"] as? [String: Any],
               let m = errObj["message"] as? String, !m.isEmpty {
                msg = m
            } else if let errStr = obj["error"] as? String, !errStr.isEmpty {
                msg = errStr
            } else {
                msg = String(decoding: data, as: UTF8.self)
            }
            return [.stateChanged(.error("\(label) 错误：\(msg)"))]

        default:
            return []
        }
    }
}

public final class OpenAIRealtimeTranslateClient: NSObject, RealtimeTranslateClient, URLSessionWebSocketDelegate, @unchecked Sendable {
    public typealias EventHandler = @Sendable (RealtimeTranslateEvent) -> Void

    private let lock = NSLock()
    private let provider: TranslationProviderID
    private let track: SpeakerTrack
    private let onEvent: EventHandler

    private var urlSession: URLSession?
    private var webSocketTask: URLSessionWebSocketTask?
    private var options: RealtimeSessionOptions?

    private var isStopped = true
    private var isReady = false
    private var reconnectAttempt = 0
    private var lastCloseCode: URLSessionWebSocketTask.CloseCode?
    private var lastCloseReason: String?

    private var receiveTask: Task<Void, Never>?
    private var pingTask: Task<Void, Never>?
    private var reconnectTask: Task<Void, Never>?

    public init(provider: TranslationProviderID, track: SpeakerTrack, onEvent: @escaping EventHandler) {
        self.provider = provider
        self.track = track
        self.onEvent = onEvent
        super.init()
    }

    deinit {
        disconnect()
    }

    private struct ResolvedEndpoint {
        let url: URL?
        let apiKey: String
        let model: String
        let voice: String
        let extraHeaders: [String: String]
    }

    private static func resolveEndpoint(
        provider: TranslationProviderID,
        config: LiveSubConfiguration,
        credentials: ProviderCredentials
    ) -> ResolvedEndpoint {
        if provider == .customRealtime {
            let model = config.customModel.trimmingCharacters(in: .whitespacesAndNewlines)
            let url = OpenAIRealtimeProtocol.webSocketURL(baseURL: config.customWSURL, model: model)
            let voice = config.customVoice.trimmingCharacters(in: .whitespacesAndNewlines)
            let headers = OpenAIRealtimeProtocol.parseExtraHeadersJSON(config.customExtraHeadersJSON)
            return ResolvedEndpoint(
                url: url,
                apiKey: credentials.customAPIKey.trimmingCharacters(in: .whitespacesAndNewlines),
                model: model,
                voice: voice.isEmpty ? "alloy" : voice,
                extraHeaders: headers
            )
        } else {
            let rawModel = config.openaiModel.trimmingCharacters(in: .whitespacesAndNewlines)
            let model = rawModel.isEmpty ? OpenAIRealtimeProtocol.defaultModel : rawModel
            let url = OpenAIRealtimeProtocol.webSocketURL(baseURL: config.openaiWSURL, model: model)
            let voice = config.openaiVoice.trimmingCharacters(in: .whitespacesAndNewlines)
            return ResolvedEndpoint(
                url: url,
                apiKey: credentials.openaiAPIKey.trimmingCharacters(in: .whitespacesAndNewlines),
                model: model,
                voice: voice.isEmpty ? "alloy" : voice,
                extraHeaders: ["OpenAI-Beta": "realtime=v1"]
            )
        }
    }

    public func connect(options: RealtimeSessionOptions) {
        disconnect()
        let ep = Self.resolveEndpoint(provider: provider, config: options.config, credentials: options.credentials)
        if ep.url == nil {
            onEvent(.stateChanged(.error("请先填写有效的 WebSocket 地址。")))
            return
        }
        guard !ep.apiKey.isEmpty else {
            onEvent(.stateChanged(.error("请先填写 \(provider.shortLabel) API Key。")))
            return
        }

        lock.lock()
        self.options = options
        self.isStopped = false
        self.isReady = false
        self.reconnectAttempt = 0
        self.lastCloseCode = nil
        self.lastCloseReason = nil
        lock.unlock()

        openSocket(isReconnect: false)
    }

    public func disconnect() {
        lock.lock()
        isStopped = true
        isReady = false
        let ws = webSocketTask
        let session = urlSession
        let rTask = receiveTask
        let pTask = pingTask
        let recTask = reconnectTask
        webSocketTask = nil
        urlSession = nil
        receiveTask = nil
        pingTask = nil
        reconnectTask = nil
        lock.unlock()

        rTask?.cancel()
        pTask?.cancel()
        recTask?.cancel()
        ws?.cancel(with: .normalClosure, reason: nil)
        session?.invalidateAndCancel()
        onEvent(.stateChanged(.idle))
    }

    public func sendAudioChunk(_ pcm16kMono: Data) {
        lock.lock()
        guard !isStopped, isReady, let ws = webSocketTask else {
            lock.unlock()
            return
        }
        lock.unlock()

        guard let json = try? OpenAIRealtimeProtocol.makeAudioAppendJSON(pcm16kMono: pcm16kMono) else {
            return
        }
        ws.send(.string(json)) { _ in }
    }

    // MARK: - Connection Test

    public static func testConnection(
        provider: TranslationProviderID,
        config: LiveSubConfiguration,
        credentials: ProviderCredentials
    ) async -> Result<String, Error> {
        let ep = resolveEndpoint(provider: provider, config: config, credentials: credentials)
        guard let url = ep.url else {
            return .failure(NSError(domain: "LiveSub", code: -1, userInfo: [
                NSLocalizedDescriptionKey: "请先填写有效的 WebSocket 地址。"
            ]))
        }
        guard !ep.apiKey.isEmpty else {
            return .failure(NSError(domain: "LiveSub", code: -2, userInfo: [
                NSLocalizedDescriptionKey: "请先填写 \(provider.shortLabel) API Key。"
            ]))
        }

        let sessionCfg = URLSessionConfiguration.default
        sessionCfg.timeoutIntervalForRequest = 12
        let session = URLSession(configuration: sessionCfg)
        defer { session.invalidateAndCancel() }

        var req = URLRequest(url: url)
        req.setValue("Bearer \(ep.apiKey)", forHTTPHeaderField: "Authorization")
        for (k, v) in ep.extraHeaders {
            req.setValue(v, forHTTPHeaderField: k)
        }

        let ws = session.webSocketTask(with: req)
        ws.resume()
        defer { ws.cancel(with: .normalClosure, reason: nil) }

        do {
            let message = try await withThrowingTaskGroup(of: URLSessionWebSocketTask.Message.self) { group in
                group.addTask { try await ws.receive() }
                group.addTask {
                    try await Task.sleep(for: .seconds(12))
                    throw NSError(domain: "LiveSub", code: -3, userInfo: [
                        NSLocalizedDescriptionKey: "连接超时（12秒），请检查网络、WSS 地址或 API Key。"
                    ])
                }
                guard let first = try await group.next() else {
                    throw NSError(domain: "LiveSub", code: -4, userInfo: [NSLocalizedDescriptionKey: "未收到服务端响应"])
                }
                group.cancelAll()
                return first
            }

            let rawData: Data
            switch message {
            case .data(let d): rawData = d
            case .string(let s): rawData = Data(s.utf8)
            @unknown default: rawData = Data()
            }

            if let obj = try? JSONSerialization.jsonObject(with: rawData) as? [String: Any] {
                let etype = (obj["type"] as? String) ?? "ok"
                if etype == "error" {
                    let err = (obj["error"] as? [String: Any])?["message"] as? String
                        ?? String(describing: obj["error"] ?? "未知错误")
                    return .failure(NSError(domain: "LiveSub", code: -5, userInfo: [
                        NSLocalizedDescriptionKey: "服务端拒绝：\(err)"
                    ]))
                }
                return .success("连接成功！（模型：\(ep.model.isEmpty ? "默认" : ep.model) · 事件：\(etype)）")
            }
            return .success("连接成功！\(provider.shortLabel) 握手通过。")
        } catch {
            return .failure(NSError(domain: "LiveSub", code: -6, userInfo: [
                NSLocalizedDescriptionKey: "连接失败：\(error.localizedDescription)"
            ]))
        }
    }

    // MARK: - Internal Socket Lifecycle

    private func openSocket(isReconnect: Bool) {
        lock.lock()
        guard !isStopped, let currentOptions = options else {
            lock.unlock()
            return
        }
        let attempt = reconnectAttempt
        lock.unlock()

        let ep = Self.resolveEndpoint(provider: provider, config: currentOptions.config, credentials: currentOptions.credentials)
        guard let url = ep.url else {
            onEvent(.stateChanged(.error("WebSocket 地址无效")))
            return
        }

        if isReconnect {
            onEvent(.stateChanged(.reconnecting(attempt: max(1, attempt), reason: "恢复 \(provider.shortLabel) 连接")))
        } else {
            onEvent(.stateChanged(.connecting))
        }

        let sessionCfg = URLSessionConfiguration.default
        sessionCfg.waitsForConnectivity = false
        sessionCfg.timeoutIntervalForRequest = 20
        sessionCfg.timeoutIntervalForResource = 0

        let session = URLSession(configuration: sessionCfg, delegate: self, delegateQueue: nil)
        var req = URLRequest(url: url)
        req.setValue("Bearer \(ep.apiKey)", forHTTPHeaderField: "Authorization")
        for (k, v) in ep.extraHeaders {
            req.setValue(v, forHTTPHeaderField: k)
        }
        let task = session.webSocketTask(with: req)
        task.maximumMessageSize = 16 * 1024 * 1024

        lock.lock()
        self.urlSession = session
        self.webSocketTask = task
        self.isReady = false
        self.lastCloseCode = nil
        self.lastCloseReason = nil
        lock.unlock()

        task.resume()

        do {
            let updateJSON = try OpenAIRealtimeProtocol.makeSessionUpdateJSON(
                model: ep.model,
                targetLanguage: currentOptions.targetLanguage,
                wantAudio: currentOptions.wantAudioOutput,
                voice: ep.voice,
                systemInstruction: currentOptions.systemInstruction
            )
            task.send(.string(updateJSON)) { [weak self] error in
                guard let self else { return }
                if let error {
                    self.handleFailure(error.localizedDescription, duringSetup: true)
                    return
                }
                self.lock.lock()
                let valid = !self.isStopped && self.webSocketTask === task
                if valid {
                    self.isReady = true
                    self.reconnectAttempt = 0
                }
                self.lock.unlock()
                if valid {
                    LiveSubLogger.log("\(self.provider.shortLabel)-\(self.track.rawValue)", "session.update sent -> LIVE")
                    self.onEvent(.stateChanged(.live))
                }
            }
        } catch {
            onEvent(.stateChanged(.error("构造 \(provider.shortLabel) 初始化请求失败：\(error.localizedDescription)")))
            return
        }

        startReceiveLoop(for: task)
        startPingLoop(for: task)
    }

    private func startReceiveLoop(for task: URLSessionWebSocketTask) {
        let label = provider.shortLabel
        let loop = Task { [weak self] in
            while !Task.isCancelled {
                do {
                    let message = try await task.receive()
                    guard let self else { return }
                    let rawData: Data
                    switch message {
                    case .data(let d): rawData = d
                    case .string(let s): rawData = Data(s.utf8)
                    @unknown default: continue
                    }
                    for evt in OpenAIRealtimeProtocol.parseServerEvent(from: rawData, label: label) {
                        self.onEvent(evt)
                    }
                } catch {
                    guard let self else { return }
                    let (stopped, ready, closeCode, closeReason) = self.readFailureContext(for: task)
                    if stopped || Task.isCancelled { return }
                    let detail = (closeReason?.isEmpty == false)
                        ? closeReason!
                        : (closeCode.map { "连接关闭 (code \($0.rawValue))" } ?? error.localizedDescription)
                    self.handleFailure(detail, duringSetup: !ready, closeCode: closeCode)
                    return
                }
            }
        }
        lock.lock()
        receiveTask?.cancel()
        receiveTask = loop
        lock.unlock()
    }

    private func startPingLoop(for task: URLSessionWebSocketTask) {
        let ping = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(20))
                guard !Task.isCancelled, let self else { return }
                let isCurrent = self.lock.withLock { (self.webSocketTask === task) && !self.isStopped }
                guard isCurrent else { return }
                task.sendPing { _ in }
            }
        }
        lock.lock()
        pingTask?.cancel()
        pingTask = ping
        lock.unlock()
    }

    private func handleFailure(
        _ detail: String,
        duringSetup: Bool,
        closeCode: URLSessionWebSocketTask.CloseCode? = nil
    ) {
        lock.lock()
        guard !isStopped else {
            lock.unlock()
            return
        }
        let oldWS = webSocketTask
        let oldSession = urlSession
        webSocketTask = nil
        urlSession = nil
        isReady = false
        receiveTask?.cancel()
        pingTask?.cancel()

        let lower = detail.lowercased()
        let isAuthError = lower.contains("401") || lower.contains("403") || lower.contains("invalid_api_key") ||
            lower.contains("unauthorized") || closeCode == .policyViolation
        if isAuthError {
            isStopped = true
            lock.unlock()
            oldWS?.cancel(with: .normalClosure, reason: nil)
            oldSession?.invalidateAndCancel()
            onEvent(.stateChanged(.error("\(provider.shortLabel) 鉴权失败：\(detail)")))
            return
        }

        reconnectAttempt += 1
        let attempt = reconnectAttempt
        if attempt > 8 {
            isStopped = true
            lock.unlock()
            oldWS?.cancel(with: .normalClosure, reason: nil)
            oldSession?.invalidateAndCancel()
            onEvent(.stateChanged(.error("\(provider.shortLabel) 多次重连失败：\(detail)")))
            return
        }
        lock.unlock()

        oldWS?.cancel(with: .normalClosure, reason: nil)
        oldSession?.invalidateAndCancel()
        LiveSubLogger.log("\(provider.shortLabel)-\(track.rawValue)", "ws error (attempt \(attempt)): \(detail)")
        onEvent(.stateChanged(.reconnecting(attempt: attempt, reason: detail)))

        let delay = min(10.0, pow(1.8, Double(attempt - 1)))
        let retry = Task { [weak self] in
            try? await Task.sleep(for: .seconds(delay))
            guard !Task.isCancelled, let self else { return }
            self.openSocket(isReconnect: true)
        }
        lock.lock()
        reconnectTask?.cancel()
        reconnectTask = retry
        lock.unlock()
    }

    private func readFailureContext(
        for task: URLSessionWebSocketTask
    ) -> (Bool, Bool, URLSessionWebSocketTask.CloseCode?, String?) {
        lock.lock()
        defer { lock.unlock() }
        if webSocketTask !== task {
            return (true, isReady, lastCloseCode, lastCloseReason)
        }
        return (isStopped, isReady, lastCloseCode, lastCloseReason)
    }

    public func urlSession(
        _ session: URLSession,
        webSocketTask: URLSessionWebSocketTask,
        didCloseWith closeCode: URLSessionWebSocketTask.CloseCode,
        reason: Data?
    ) {
        lock.lock()
        if self.webSocketTask === webSocketTask {
            self.lastCloseCode = closeCode
            if let reason, let text = String(data: reason, encoding: .utf8), !text.isEmpty {
                self.lastCloseReason = text
            }
        }
        lock.unlock()
    }
}
