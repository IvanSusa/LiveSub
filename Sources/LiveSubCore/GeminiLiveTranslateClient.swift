import Foundation

public enum GeminiLiveEvent: Sendable {
    case stateChanged(TrackConnectionState)
    case inputTranscript(text: String, languageCode: String?, isInterim: Bool)
    case outputTranscript(text: String, languageCode: String?)
    case translatedAudioPCM24k(Data)
    case turnComplete
    case interrupted
}

public struct GeminiSessionOptions: Sendable {
    public let apiKey: String
    public let model: String
    public let targetLanguageCode: String
    public let echoTargetLanguage: Bool
    public let systemInstruction: String

    public init(
        apiKey: String,
        model: String = GeminiLiveProtocol.defaultModel,
        targetLanguageCode: String,
        echoTargetLanguage: Bool,
        systemInstruction: String
    ) {
        self.apiKey = apiKey
        self.model = model
        self.targetLanguageCode = targetLanguageCode
        self.echoTargetLanguage = echoTargetLanguage
        self.systemInstruction = systemInstruction
    }
}

/// Manages one bidirectional WebSocket session with Gemini Live Translate,
/// including setup negotiation, binary/text frame decoding, keep-alive pings,
/// session resumption, GoAway handling, and exponential backoff reconnection.
public final class GeminiLiveTranslateClient: NSObject, URLSessionWebSocketDelegate, @unchecked Sendable {
    public typealias EventHandler = @Sendable (GeminiLiveEvent) -> Void

    private let lock = NSLock()
    private let track: SpeakerTrack
    private let onEvent: EventHandler

    private var urlSession: URLSession?
    private var webSocketTask: URLSessionWebSocketTask?
    private var options: GeminiSessionOptions?

    private var isStopped = true
    private var isSetupComplete = false
    private var includeSessionManagement = true
    private var resumptionHandle: String?
    private var reconnectAttempt = 0
    private var lastCloseCode: URLSessionWebSocketTask.CloseCode?
    private var lastCloseReason: String?
    private var lastAudioSentUptime: TimeInterval = 0

    private var receiveTask: Task<Void, Never>?
    private var pingTask: Task<Void, Never>?
    private var keepAliveAudioTask: Task<Void, Never>?
    private var reconnectTask: Task<Void, Never>?
    private var proactiveRefreshTask: Task<Void, Never>?

    public init(track: SpeakerTrack, onEvent: @escaping EventHandler) {
        self.track = track
        self.onEvent = onEvent
        super.init()
    }

    deinit {
        disconnect()
    }

    public func connect(options: GeminiSessionOptions) {
        disconnect()

        lock.lock()
        self.options = options
        self.isStopped = false
        self.isSetupComplete = false
        self.includeSessionManagement = true
        self.resumptionHandle = nil
        self.reconnectAttempt = 0
        self.lastCloseCode = nil
        self.lastCloseReason = nil
        lock.unlock()

        openSocket(isReconnect: false)
    }

    public func disconnect() {
        lock.lock()
        isStopped = true
        isSetupComplete = false
        let ws = webSocketTask
        let session = urlSession
        let rTask = receiveTask
        let pTask = pingTask
        let kaTask = keepAliveAudioTask
        let recTask = reconnectTask
        let refTask = proactiveRefreshTask
        webSocketTask = nil
        urlSession = nil
        receiveTask = nil
        pingTask = nil
        keepAliveAudioTask = nil
        reconnectTask = nil
        proactiveRefreshTask = nil
        lock.unlock()

        rTask?.cancel()
        pTask?.cancel()
        kaTask?.cancel()
        recTask?.cancel()
        refTask?.cancel()
        ws?.cancel(with: .normalClosure, reason: nil)
        session?.invalidateAndCancel()
        onEvent(.stateChanged(.idle))
    }

    public func sendAudioChunk(_ pcm16kMono: Data) {
        lock.lock()
        guard !isStopped, isSetupComplete, let ws = webSocketTask else {
            lock.unlock()
            return
        }
        lastAudioSentUptime = ProcessInfo.processInfo.systemUptime
        lock.unlock()

        guard let json = try? GeminiLiveProtocol.makeAudioChunkJSON(pcm16kMono: pcm16kMono) else {
            return
        }
        ws.send(.string(json)) { _ in }
    }

    // MARK: - Connection Testing

    public static func testConnection(
        apiKey: String,
        model: String = GeminiLiveProtocol.defaultModel,
        targetLanguageCode: String = "zh-Hans"
    ) async -> Result<String, Error> {
        let trimmed = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else {
            return .failure(NSError(
                domain: "LiveSub",
                code: -1,
                userInfo: [NSLocalizedDescriptionKey: "请先填写 Gemini API Key。"]
            ))
        }
        let resolvedModel = model.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            ? GeminiLiveProtocol.defaultModel
            : model.trimmingCharacters(in: .whitespacesAndNewlines)

        final class ContinuationBox: @unchecked Sendable {
            private let lock = NSLock()
            private var resolved = false
            private var cont: CheckedContinuation<Result<String, Error>, Never>?

            func set(_ c: CheckedContinuation<Result<String, Error>, Never>) {
                lock.lock()
                cont = c
                lock.unlock()
            }

            func finish(_ result: Result<String, Error>) {
                lock.lock()
                guard !resolved else {
                    lock.unlock()
                    return
                }
                resolved = true
                let c = cont
                cont = nil
                lock.unlock()
                c?.resume(returning: result)
            }
        }

        let box = ContinuationBox()
        var holder: GeminiLiveTranslateClient?

        let result = await withCheckedContinuation { (continuation: CheckedContinuation<Result<String, Error>, Never>) in
            box.set(continuation)

            let client = GeminiLiveTranslateClient(track: .remote) { event in
                switch event {
                case .stateChanged(.live):
                    box.finish(.success("连接成功！Gemini Live Translate (\(resolvedModel)) 就绪。"))
                case .stateChanged(.error(let msg)):
                    box.finish(.failure(NSError(
                        domain: "LiveSub",
                        code: -2,
                        userInfo: [NSLocalizedDescriptionKey: msg]
                    )))
                default:
                    break
                }
            }
            holder = client

            client.connect(options: GeminiSessionOptions(
                apiKey: trimmed,
                model: resolvedModel,
                targetLanguageCode: targetLanguageCode,
                echoTargetLanguage: false,
                systemInstruction: ""
            ))

            Task {
                try? await Task.sleep(for: .seconds(12))
                box.finish(.failure(NSError(
                    domain: "LiveSub",
                    code: -3,
                    userInfo: [NSLocalizedDescriptionKey: "连接超时（12秒）。请检查网络或确认 API Key 与模型权限。"]
                )))
            }
        }

        holder?.disconnect()
        return result
    }

    // MARK: - Internal Socket Lifecycle

    private func openSocket(isReconnect: Bool) {
        lock.lock()
        guard !isStopped, let currentOptions = options else {
            lock.unlock()
            return
        }
        let useSessionMgmt = includeSessionManagement
        let handle = resumptionHandle
        let attempt = reconnectAttempt
        lock.unlock()

        guard let url = GeminiLiveProtocol.webSocketURL(apiKey: currentOptions.apiKey) else {
            onEvent(.stateChanged(.error("API URL 无效")))
            return
        }

        if isReconnect {
            onEvent(.stateChanged(.reconnecting(attempt: max(1, attempt), reason: "恢复实时连接")))
        } else {
            onEvent(.stateChanged(.connecting))
        }

        let config = URLSessionConfiguration.default
        config.waitsForConnectivity = false
        config.timeoutIntervalForRequest = 20
        config.timeoutIntervalForResource = 0

        let session = URLSession(configuration: config, delegate: self, delegateQueue: nil)
        let task = session.webSocketTask(with: url)
        task.maximumMessageSize = 16 * 1024 * 1024

        lock.lock()
        self.urlSession = session
        self.webSocketTask = task
        self.isSetupComplete = false
        self.lastCloseCode = nil
        self.lastCloseReason = nil
        lock.unlock()

        task.resume()

        do {
            let setupJSON = try GeminiLiveProtocol.makeSetupJSON(
                model: currentOptions.model,
                targetLanguageCode: currentOptions.targetLanguageCode,
                echoTargetLanguage: currentOptions.echoTargetLanguage,
                systemInstruction: currentOptions.systemInstruction,
                resumptionHandle: handle,
                includeSessionManagement: useSessionMgmt
            )
            task.send(.string(setupJSON)) { [weak self] error in
                if let error {
                    self?.handleConnectionFailure(error.localizedDescription, duringSetup: true)
                }
            }
        } catch {
            onEvent(.stateChanged(.error("构造初始化请求失败：\(error.localizedDescription)")))
            return
        }

        startReceiveLoop(for: task)
        startPingLoop(for: task)
        startSilenceKeepAliveLoop(for: task)
        scheduleProactiveRefresh()
    }

    private func startReceiveLoop(for task: URLSessionWebSocketTask) {
        let loop = Task { [weak self] in
            while !Task.isCancelled {
                do {
                    let message = try await task.receive()
                    guard let self else { return }
                    self.processWebSocketMessage(message)
                } catch {
                    guard let self else { return }
                    let (stopped, setupDone, closeCode, closeReason) = self.readFailureContext(for: task)
                    if stopped || Task.isCancelled { return }

                    let detail: String
                    if let reason = closeReason, !reason.isEmpty {
                        detail = reason
                    } else if let code = closeCode {
                        detail = "连接关闭 (code \(code.rawValue))"
                    } else {
                        detail = error.localizedDescription
                    }
                    self.handleConnectionFailure(detail, duringSetup: !setupDone, closeCode: closeCode)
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
                let isCurrent = self.lock.withLock {
                    (self.webSocketTask === task) && !self.isStopped
                }
                guard isCurrent else { return }

                task.sendPing { _ in }
            }
        }

        lock.lock()
        pingTask?.cancel()
        pingTask = ping
        lock.unlock()
    }

    private func startSilenceKeepAliveLoop(for task: URLSessionWebSocketTask) {
        // Send a tiny 100 ms digital silence heartbeat if no audio was sent for >= 2.5 s
        // so Gemini Live Translate's continuous audio stream stays warm across long pauses
        // while still saving > 95% of idle silence tokens.
        let silenceChunk = Data(repeating: 0, count: AudioChunkGate.defaultChunkBytes)
        let ka = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(2.5))
                guard !Task.isCancelled, let self else { return }
                let shouldSend: Bool = self.lock.withLock {
                    guard !self.isStopped, self.isSetupComplete, self.webSocketTask === task else {
                        return false
                    }
                    return (ProcessInfo.processInfo.systemUptime - self.lastAudioSentUptime) >= 2.4
                }
                if shouldSend {
                    self.sendAudioChunk(silenceChunk)
                }
            }
        }
        lock.lock()
        keepAliveAudioTask?.cancel()
        keepAliveAudioTask = ka
        lock.unlock()
    }

    private func scheduleProactiveRefresh() {
        // Live API WebSocket connections have ~10 min lifetime; if server doesn't send GoAway,
        // proactively rotate at 9 min using the latest resumptionHandle.
        let refresh = Task { [weak self] in
            try? await Task.sleep(for: .seconds(540))
            guard !Task.isCancelled, let self else { return }
            self.triggerSeamlessReconnect(reason: "定时无感续期")
        }
        lock.lock()
        proactiveRefreshTask?.cancel()
        proactiveRefreshTask = refresh
        lock.unlock()
    }

    private func processWebSocketMessage(_ message: URLSessionWebSocketTask.Message) {
        let rawData: Data
        switch message {
        case .data(let data):
            rawData = data
        case .string(let text):
            rawData = Data(text.utf8)
        @unknown default:
            return
        }

        guard let decoded = try? GeminiLiveProtocol.decodeServerMessage(from: rawData) else {
            return
        }

        if decoded.setupComplete != nil {
            lock.lock()
            isSetupComplete = true
            reconnectAttempt = 0
            lock.unlock()
            LiveSubLogger.log("Gemini-\(track.rawValue)", "setupComplete")
            onEvent(.stateChanged(.live))
        }

        if let resumption = decoded.sessionResumptionUpdate,
           resumption.resumable == true,
           let newHandle = resumption.newHandle,
           !newHandle.isEmpty {
            lock.lock()
            resumptionHandle = newHandle
            lock.unlock()
        }

        if decoded.goAway != nil {
            triggerSeamlessReconnect(reason: "服务端 GoAway 无感切换")
        }

        if let content = decoded.serverContent {
            if let interim = content.interimInputTranscription, let text = interim.text, !text.isEmpty {
                onEvent(.inputTranscript(text: text, languageCode: interim.languageCode, isInterim: true))
            }
            if let input = content.inputTranscription, let text = input.text, !text.isEmpty {
                onEvent(.inputTranscript(text: text, languageCode: input.languageCode, isInterim: false))
            }
            if let output = content.outputTranscription, let text = output.text, !text.isEmpty {
                onEvent(.outputTranscript(text: text, languageCode: output.languageCode))
            }
            if let parts = content.modelTurn?.parts {
                for part in parts {
                    if let base64 = part.inlineData?.data,
                       let audioBytes = Data(base64Encoded: base64),
                       !audioBytes.isEmpty {
                        let db = AudioChunkGate.computeDecibels(pcm16Data: audioBytes)
                        if db > -44.0 {
                            LiveSubLogger.log("Gemini-\(track.rawValue)", "audioOut bytes=\(audioBytes.count) dB=\(String(format: "%.1f", db))")
                        }
                        onEvent(.translatedAudioPCM24k(audioBytes))
                    }
                }
            }
            if content.interrupted == true {
                onEvent(.interrupted)
            }
            if content.turnComplete == true || content.generationComplete == true {
                onEvent(.turnComplete)
            }
        }
    }

    private func triggerSeamlessReconnect(reason: String) {
        lock.lock()
        guard !isStopped else {
            lock.unlock()
            return
        }
        let oldWS = webSocketTask
        let oldSession = urlSession
        webSocketTask = nil
        urlSession = nil
        receiveTask?.cancel()
        pingTask?.cancel()
        keepAliveAudioTask?.cancel()
        proactiveRefreshTask?.cancel()
        reconnectAttempt = 1
        lock.unlock()

        oldWS?.cancel(with: .goingAway, reason: nil)
        oldSession?.invalidateAndCancel()
        openSocket(isReconnect: true)
    }

    private func handleConnectionFailure(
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
        isSetupComplete = false
        receiveTask?.cancel()
        pingTask?.cancel()
        keepAliveAudioTask?.cancel()
        proactiveRefreshTask?.cancel()

        // If the preview model rejected sessionResumption / contextWindowCompression with 1007,
        // automatically fall back to minimal setup once and reconnect immediately.
        if duringSetup && includeSessionManagement &&
            (closeCode == .invalidFramePayloadData || detail.lowercased().contains("invalid") || detail.lowercased().contains("not supported")) {
            includeSessionManagement = false
            resumptionHandle = nil
            lock.unlock()
            oldWS?.cancel(with: .normalClosure, reason: nil)
            oldSession?.invalidateAndCancel()
            openSocket(isReconnect: false)
            return
        }

        // Fatal auth/key/model errors shouldn't loop forever.
        let lower = detail.lowercased()
        let isAuthOrFatal = lower.contains("api key") ||
            lower.contains("unauthenticated") ||
            lower.contains("permission denied") ||
            lower.contains("quota") ||
            lower.contains("not found") ||
            closeCode == .policyViolation

        if isAuthOrFatal && duringSetup {
            isStopped = true
            lock.unlock()
            oldWS?.cancel(with: .normalClosure, reason: nil)
            oldSession?.invalidateAndCancel()
            onEvent(.stateChanged(.error(detail)))
            return
        }

        reconnectAttempt += 1
        let attempt = reconnectAttempt
        if attempt > 8 {
            isStopped = true
            lock.unlock()
            oldWS?.cancel(with: .normalClosure, reason: nil)
            oldSession?.invalidateAndCancel()
            onEvent(.stateChanged(.error("多次重连失败：\(detail)")))
            return
        }
        lock.unlock()

        oldWS?.cancel(with: .normalClosure, reason: nil)
        oldSession?.invalidateAndCancel()

        onEvent(.stateChanged(.reconnecting(attempt: attempt, reason: detail)))

        let delaySeconds = min(8.0, pow(1.6, Double(attempt - 1)) * 0.8)
        let retry = Task { [weak self] in
            try? await Task.sleep(for: .seconds(delaySeconds))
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
    ) -> (stopped: Bool, setupDone: Bool, closeCode: URLSessionWebSocketTask.CloseCode?, closeReason: String?) {
        lock.lock()
        defer { lock.unlock() }
        if webSocketTask !== task {
            return (true, isSetupComplete, lastCloseCode, lastCloseReason)
        }
        return (isStopped, isSetupComplete, lastCloseCode, lastCloseReason)
    }

    // MARK: - URLSessionWebSocketDelegate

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
