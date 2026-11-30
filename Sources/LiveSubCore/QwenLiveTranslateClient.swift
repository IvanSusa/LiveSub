import Foundation

/// Protocol helpers for Alibaba Cloud DashScope / Model Studio Qwen LiveTranslate
/// (`qwen3.8-livetranslate-flash-realtime` & `qwen3.5-livetranslate-flash-realtime`).
public enum QwenLiveTranslateProtocol {
    public static let defaultModel = "qwen3.8-livetranslate-flash-realtime"

    public static func webSocketURL(config: LiveSubConfiguration) -> URL? {
        let model = config.qwenModel.trimmingCharacters(in: .whitespacesAndNewlines)
        let resolvedModel = model.isEmpty ? defaultModel : model

        let custom = config.qwenCustomWSURL.trimmingCharacters(in: .whitespacesAndNewlines)
        if !custom.isEmpty {
            if custom.contains("model=") {
                return URL(string: custom)
            }
            var comps = URLComponents(string: custom)
            var items = comps?.queryItems ?? []
            items.append(URLQueryItem(name: "model", value: resolvedModel))
            comps?.queryItems = items
            return comps?.url
        }

        let wsID = config.qwenWorkspaceID.trimmingCharacters(in: .whitespacesAndNewlines)
        let regionRaw = config.qwenRegion.trimmingCharacters(in: .whitespacesAndNewlines)
        let region = regionRaw.isEmpty ? "cn-beijing" : regionRaw

        let base: String
        if !wsID.isEmpty {
            base = "wss://\(wsID).\(region).maas.aliyuncs.com/api-ws/v1/realtime"
        } else if region == "ap-southeast-1" {
            base = "wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime"
        } else {
            base = "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
        }

        var comps = URLComponents(string: base)
        comps?.queryItems = [URLQueryItem(name: "model", value: resolvedModel)]
        return comps?.url
    }

    public static func makeSessionUpdateJSON(
        targetLanguage: TranslationLanguage,
        wantAudio: Bool,
        voiceCloneMode: String = "once",
        fallbackVoice: String = "Cherry",
        glossaryPrompt: String = ""
    ) throws -> String {
        let modalities = wantAudio ? ["text", "audio"] : ["text"]
        let cloneMode = ["once", "always", "never"].contains(voiceCloneMode) ? voiceCloneMode : "once"
        let enableClone = (cloneMode != "never") && wantAudio
        let trimmedFallback = fallbackVoice.trimmingCharacters(in: .whitespacesAndNewlines)
        let voiceName = enableClone ? "default" : (trimmedFallback.isEmpty ? "Cherry" : trimmedFallback)

        var audioOutput: [String: Any] = ["voice": voiceName]
        if enableClone {
            audioOutput["voice_clone"] = ["mode": cloneMode]
        }

        var session: [String: Any] = [
            "modalities": modalities,
            "output_modalities": modalities,
            "input_audio_format": "pcm16",
            "output_audio_format": "pcm24",
            "voice": voiceName,
            "enable_voice_clone": enableClone,
            "voice_clone_options": ["frequency": cloneMode],
            "audio": [
                "input": ["turn_detection": ["type": "server_vad"]],
                "output": audioOutput
            ],
            "translation_options": [
                "target_language": targetLanguage.isoShortCode
            ]
        ]

        let trimmedGlossary = glossaryPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        if !trimmedGlossary.isEmpty {
            session["instructions"] = trimmedGlossary
        }

        let payload: [String: Any] = [
            "event_id": "evt_\(UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(12))",
            "type": "session.update",
            "session": session
        ]
        let data = try JSONSerialization.data(withJSONObject: payload, options: [])
        return String(decoding: data, as: UTF8.self)
    }

    public static func makeAudioAppendJSON(pcm16kMono: Data) throws -> String {
        let payload: [String: Any] = [
            "event_id": "aud_\(UUID().uuidString.replacingOccurrences(of: "-", with: "").prefix(10))",
            "type": "input_audio_buffer.append",
            "audio": pcm16kMono.base64EncodedString()
        ]
        let data = try JSONSerialization.data(withJSONObject: payload, options: [])
        return String(decoding: data, as: UTF8.self)
    }

    public static func parseServerEvent(from data: Data) -> [RealtimeTranslateEvent] {
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let etype = obj["type"] as? String else {
            return []
        }

        switch etype {
        case "conversation.item.input_audio_transcription.delta",
             "conversation.item.input_audio_transcription.text",
             "conversation.item.input_audio_transcription.completed":
            let text = (obj["delta"] as? String)
                ?? (obj["stash"] as? String)
                ?? (obj["transcript"] as? String)
                ?? (obj["text"] as? String)
                ?? ""
            guard !text.isEmpty else { return [] }
            let isInterim = etype != "conversation.item.input_audio_transcription.completed"
            return [.inputTranscript(text: text, languageCode: obj["language"] as? String, isInterim: isInterim)]

        case "response.audio_transcript.delta",
             "response.output_audio_transcript.delta",
             "response.text.delta":
            let delta = (obj["delta"] as? String) ?? ""
            guard !delta.isEmpty else { return [] }
            return [.outputTranscript(text: delta, languageCode: nil)]

        case "response.audio.delta",
             "response.output_audio.delta":
            guard let b64 = obj["delta"] as? String,
                  let pcm = Data(base64Encoded: b64),
                  !pcm.isEmpty else { return [] }
            return [.translatedAudioPCM24k(pcm)]

        case "response.done",
             "response.audio_transcript.done",
             "response.output_audio_transcript.done":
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
            return [.stateChanged(.error("千问服务端错误：\(msg)"))]

        default:
            return []
        }
    }
}

public final class QwenLiveTranslateClient: NSObject, RealtimeTranslateClient, URLSessionWebSocketDelegate, @unchecked Sendable {
    public typealias EventHandler = @Sendable (RealtimeTranslateEvent) -> Void

    private let lock = NSLock()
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

    public init(track: SpeakerTrack, onEvent: @escaping EventHandler) {
        self.track = track
        self.onEvent = onEvent
        super.init()
    }

    deinit {
        disconnect()
    }

    public func connect(options: RealtimeSessionOptions) {
        disconnect()
        let key = options.credentials.qwenAPIKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty else {
            onEvent(.stateChanged(.error("请先填写阿里云百炼 DashScope API Key。")))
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

        guard let json = try? QwenLiveTranslateProtocol.makeAudioAppendJSON(pcm16kMono: pcm16kMono) else {
            return
        }
        ws.send(.string(json)) { _ in }
    }

    // MARK: - Connection Test

    public static func testConnection(
        config: LiveSubConfiguration,
        credentials: ProviderCredentials
    ) async -> Result<String, Error> {
        let key = credentials.qwenAPIKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty else {
            return .failure(NSError(domain: "LiveSub", code: -1, userInfo: [
                NSLocalizedDescriptionKey: "请先填写阿里云百炼 DashScope API Key。"
            ]))
        }
        guard let url = QwenLiveTranslateProtocol.webSocketURL(config: config) else {
            return .failure(NSError(domain: "LiveSub", code: -2, userInfo: [
                NSLocalizedDescriptionKey: "千问 WebSocket 地址无效。"
            ]))
        }

        let sessionCfg = URLSessionConfiguration.default
        sessionCfg.timeoutIntervalForRequest = 12
        let session = URLSession(configuration: sessionCfg)
        defer { session.invalidateAndCancel() }

        var req = URLRequest(url: url)
        req.setValue("Bearer \(key)", forHTTPHeaderField: "Authorization")

        let ws = session.webSocketTask(with: req)
        ws.resume()
        defer { ws.cancel(with: .normalClosure, reason: nil) }

        do {
            let updateJSON = try QwenLiveTranslateProtocol.makeSessionUpdateJSON(
                targetLanguage: config.remoteTargetLanguage,
                wantAudio: true,
                voiceCloneMode: config.qwenVoiceCloneMode,
                fallbackVoice: config.qwenVoice
            )
            try await ws.send(.string(updateJSON))

            let message = try await withThrowingTaskGroup(of: URLSessionWebSocketTask.Message.self) { group in
                group.addTask { try await ws.receive() }
                group.addTask {
                    try await Task.sleep(for: .seconds(12))
                    throw NSError(domain: "LiveSub", code: -3, userInfo: [
                        NSLocalizedDescriptionKey: "千问连接超时（12秒），请检查网络或 API Key。"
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
                let etype = (obj["type"] as? String) ?? "connected"
                if etype == "error" {
                    let err = (obj["error"] as? [String: Any])?["message"] as? String
                        ?? String(describing: obj["error"] ?? "未知错误")
                    return .failure(NSError(domain: "LiveSub", code: -5, userInfo: [
                        NSLocalizedDescriptionKey: "千问拒绝连接：\(err)"
                    ]))
                }
                let modelName = config.qwenModel.trimmingCharacters(in: .whitespacesAndNewlines)
                return .success("连接成功！千问已就绪（\(modelName.isEmpty ? QwenLiveTranslateProtocol.defaultModel : modelName) · \(etype)）。")
            }
            return .success("连接成功！阿里云百炼千问握手通过。")
        } catch {
            return .failure(NSError(domain: "LiveSub", code: -6, userInfo: [
                NSLocalizedDescriptionKey: "千问连接失败：\(error.localizedDescription)"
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

        guard let url = QwenLiveTranslateProtocol.webSocketURL(config: currentOptions.config) else {
            onEvent(.stateChanged(.error("千问 WebSocket 地址无效")))
            return
        }

        if isReconnect {
            onEvent(.stateChanged(.reconnecting(attempt: max(1, attempt), reason: "恢复千问实时连接")))
        } else {
            onEvent(.stateChanged(.connecting))
        }

        let sessionCfg = URLSessionConfiguration.default
        sessionCfg.waitsForConnectivity = false
        sessionCfg.timeoutIntervalForRequest = 20
        sessionCfg.timeoutIntervalForResource = 0

        let session = URLSession(configuration: sessionCfg, delegate: self, delegateQueue: nil)
        var req = URLRequest(url: url)
        req.setValue(
            "Bearer \(currentOptions.credentials.qwenAPIKey.trimmingCharacters(in: .whitespacesAndNewlines))",
            forHTTPHeaderField: "Authorization"
        )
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
            let updateJSON = try QwenLiveTranslateProtocol.makeSessionUpdateJSON(
                targetLanguage: currentOptions.targetLanguage,
                wantAudio: currentOptions.wantAudioOutput,
                voiceCloneMode: currentOptions.config.qwenVoiceCloneMode,
                fallbackVoice: currentOptions.config.qwenVoice,
                glossaryPrompt: currentOptions.glossaryPrompt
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
                    LiveSubLogger.log("Qwen-\(self.track.rawValue)", "session.update sent -> LIVE")
                    self.onEvent(.stateChanged(.live))
                }
            }
        } catch {
            onEvent(.stateChanged(.error("构造千问初始化请求失败：\(error.localizedDescription)")))
            return
        }

        startReceiveLoop(for: task)
        startPingLoop(for: task)
    }

    private func startReceiveLoop(for task: URLSessionWebSocketTask) {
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
                    for evt in QwenLiveTranslateProtocol.parseServerEvent(from: rawData) {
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
        let isAuthError = lower.contains("401") || lower.contains("403") || lower.contains("invalidapikey") ||
            lower.contains("unauthorized") || closeCode == .policyViolation
        if isAuthError {
            isStopped = true
            lock.unlock()
            oldWS?.cancel(with: .normalClosure, reason: nil)
            oldSession?.invalidateAndCancel()
            onEvent(.stateChanged(.error("阿里云百炼鉴权失败：\(detail)")))
            return
        }

        reconnectAttempt += 1
        let attempt = reconnectAttempt
        if attempt > 8 {
            isStopped = true
            lock.unlock()
            oldWS?.cancel(with: .normalClosure, reason: nil)
            oldSession?.invalidateAndCancel()
            onEvent(.stateChanged(.error("千问多次重连失败：\(detail)")))
            return
        }
        lock.unlock()

        oldWS?.cancel(with: .normalClosure, reason: nil)
        oldSession?.invalidateAndCancel()
        LiveSubLogger.log("Qwen-\(track.rawValue)", "ws error (attempt \(attempt)): \(detail)")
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
