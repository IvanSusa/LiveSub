import Foundation
import zlib

/// ByteDance Volcano Engine — Doubao Simultaneous Interpretation 2.0 (Seed LiveInterpret 2.0).
/// Zero-dependency pure-Swift Protobuf wire encoder/decoder matching Volcano Engine AST v2.
public enum DoubaoASTProtocol {
    public static let defaultURL = "wss://openspeech.bytedance.com/api/v4/ast/v2/translate"
    public static let defaultResourceID = "volc.service_type.10053"

    // Event IDs in Volcano Engine AST v2 protocol
    public static let evtStartSession: UInt64 = 100
    public static let evtTaskRequest: UInt64 = 200
    public static let evtFinishSession: UInt64 = 102

    public static let evtSessionStarted: UInt64 = 150
    public static let evtSourceSubtitleResponse: UInt64 = 651
    public static let evtTranslationSubtitleResponse: UInt64 = 654
    public static let evtTTSResponse: UInt64 = 352
    public static let evtSessionFailed: UInt64 = 153

    public struct ParsedServerFrame: Sendable, Equatable {
        public let eventID: UInt64
        public let text: String
        public let audio: Data
        public let error: String
    }

    // MARK: - Minimal Protobuf Wire Helpers

    private static func encodeVarint(_ value: UInt64) -> Data {
        var out = Data()
        var v = value
        while true {
            let b = UInt8(v & 0x7F)
            v >>= 7
            if v != 0 {
                out.append(b | 0x80)
            } else {
                out.append(b)
                break
            }
        }
        return out
    }

    private static func pbVarint(_ fieldNo: UInt64, _ value: UInt64) -> Data {
        var d = encodeVarint((fieldNo << 3) | 0)
        d.append(encodeVarint(value))
        return d
    }

    private static func pbBytes(_ fieldNo: UInt64, _ data: Data) -> Data {
        var d = encodeVarint((fieldNo << 3) | 2)
        d.append(encodeVarint(UInt64(data.count)))
        d.append(data)
        return d
    }

    private static func pbString(_ fieldNo: UInt64, _ string: String) -> Data {
        pbBytes(fieldNo, Data(string.utf8))
    }

    private enum ProtoValue {
        case varint(UInt64)
        case bytes(Data)
    }

    private static func readVarint(_ data: Data, from start: Int) -> (UInt64, Int)? {
        var pos = start
        var shift: UInt64 = 0
        var result: UInt64 = 0
        while pos < data.count {
            let b = data[pos]
            pos += 1
            result |= UInt64(b & 0x7F) << shift
            if (b & 0x80) == 0 {
                return (result, pos)
            }
            shift += 7
            if shift > 63 { return nil }
        }
        return nil
    }

    private static func decodeProtoFields(_ data: Data) -> [(fieldNo: UInt64, wireType: UInt64, value: ProtoValue)] {
        var fields: [(UInt64, UInt64, ProtoValue)] = []
        var pos = 0
        let count = data.count
        while pos < count {
            guard let (tag, nextPos) = readVarint(data, from: pos) else { break }
            pos = nextPos
            let fieldNo = tag >> 3
            let wireType = tag & 0x07
            switch wireType {
            case 0:
                guard let (val, afterVal) = readVarint(data, from: pos) else { return fields }
                pos = afterVal
                fields.append((fieldNo, wireType, .varint(val)))
            case 2:
                guard let (len64, afterLen) = readVarint(data, from: pos) else { return fields }
                let len = Int(len64)
                guard len >= 0, afterLen + len <= count else { return fields }
                let slice = data.subdata(in: afterLen..<(afterLen + len))
                pos = afterLen + len
                fields.append((fieldNo, wireType, .bytes(slice)))
            case 1:
                guard pos + 8 <= count else { return fields }
                pos += 8
            case 5:
                guard pos + 4 <= count else { return fields }
                pos += 4
            default:
                return fields
            }
        }
        return fields
    }

    private static func gunzip(_ data: Data) -> Data? {
        guard !data.isEmpty else { return nil }
        var stream = z_stream()
        guard inflateInit2_(&stream, 16 + MAX_WBITS, ZLIB_VERSION, Int32(MemoryLayout<z_stream>.size)) == Z_OK else {
            return nil
        }
        defer { inflateEnd(&stream) }

        var output = Data()
        let chunkSize = 16_384
        var buffer = [UInt8](repeating: 0, count: chunkSize)

        let status: Int32 = data.withUnsafeBytes { rawIn in
            guard let base = rawIn.bindMemory(to: Bytef.self).baseAddress else { return Z_DATA_ERROR }
            stream.next_in = UnsafeMutablePointer(mutating: base)
            stream.avail_in = uInt(data.count)

            var ret: Int32 = Z_OK
            while ret == Z_OK {
                let written: Int = buffer.withUnsafeMutableBytes { rawOut in
                    guard let outPtr = rawOut.bindMemory(to: Bytef.self).baseAddress else { return 0 }
                    stream.next_out = outPtr
                    stream.avail_out = uInt(chunkSize)
                    ret = inflate(&stream, Z_NO_FLUSH)
                    return chunkSize - Int(stream.avail_out)
                }
                if written > 0 {
                    output.append(buffer, count: written)
                }
            }
            return ret
        }

        return (status == Z_STREAM_END || !output.isEmpty) ? output : nil
    }

    // MARK: - Public Protocol API

    public static func buildHeaders(config: LiveSubConfiguration, credentials: ProviderCredentials) -> [String: String] {
        let resID = config.doubaoResourceID.trimmingCharacters(in: .whitespacesAndNewlines)
        return [
            "X-Api-App-Key": credentials.doubaoAppKey.trimmingCharacters(in: .whitespacesAndNewlines),
            "X-Api-Access-Key": credentials.doubaoAccessKey.trimmingCharacters(in: .whitespacesAndNewlines),
            "X-Api-Resource-Id": resID.isEmpty ? defaultResourceID : resID,
            "X-Api-Connect-Id": UUID().uuidString.lowercased()
        ]
    }

    public static func buildStartSessionPayload(
        sessionID: String,
        targetLanguage: TranslationLanguage,
        mode: String = "s2s",
        sourceLanguageISO: String = "zh"
    ) -> Data {
        let targetISO = targetLanguage.isoShortCode
        let srcISO = (targetISO == "zh") ? "en" : sourceLanguageISO

        let reqMeta = pbString(2, sessionID)
        let userMsg = pbString(1, "livesub_macos")
        var srcAudio = pbString(1, "pcm")
        srcAudio.append(pbVarint(3, 16_000))
        srcAudio.append(pbVarint(4, 16))
        srcAudio.append(pbVarint(5, 1))

        var dstAudio = pbString(1, "pcm")
        dstAudio.append(pbVarint(3, 24_000))

        var reqCfg = pbString(1, mode)
        reqCfg.append(pbString(2, srcISO))
        reqCfg.append(pbString(3, targetISO))

        var out = Data()
        out.append(pbBytes(1, reqMeta))
        out.append(pbVarint(2, evtStartSession))
        out.append(pbBytes(3, userMsg))
        out.append(pbBytes(4, srcAudio))
        out.append(pbBytes(5, dstAudio))
        out.append(pbBytes(6, reqCfg))
        return out
    }

    public static func buildAudioChunkPayload(sessionID: String, pcm16kMono: Data) -> Data {
        let reqMeta = pbString(2, sessionID)
        let srcAudio = pbBytes(6, pcm16kMono)
        var out = Data()
        out.append(pbBytes(1, reqMeta))
        out.append(pbVarint(2, evtTaskRequest))
        out.append(pbBytes(4, srcAudio))
        return out
    }

    public static func buildFinishSessionPayload(sessionID: String) -> Data {
        var out = Data()
        out.append(pbBytes(1, pbString(2, sessionID)))
        out.append(pbVarint(2, evtFinishSession))
        return out
    }

    public static func packFrame(payload: Data, messageType: UInt8 = 0x1) -> Data {
        var out = Data([0x11, (messageType << 4) & 0xF0, 0x00, 0x00])
        var lenBE = UInt32(payload.count).bigEndian
        out.append(Data(bytes: &lenBE, count: 4))
        out.append(payload)
        return out
    }

    public static func parseServerFrame(_ raw: Data) -> ParsedServerFrame {
        var payload = raw
        if raw.count >= 8, (raw[0] >> 4) == 1, (raw[0] & 0x0F) >= 1 {
            let hdrBytes = Int(raw[0] & 0x0F) * 4
            let comp = raw[2] & 0x0F
            if raw.count >= hdrBytes + 4 {
                let lenSlice = raw.subdata(in: hdrBytes..<(hdrBytes + 4))
                let declaredLen = lenSlice.withUnsafeBytes { ptr -> Int in
                    Int(UInt32(bigEndian: ptr.load(as: UInt32.self)))
                }
                if declaredLen == raw.count - (hdrBytes + 4) {
                    var body = raw.subdata(in: (hdrBytes + 4)..<raw.count)
                    if comp == 0x1, let unzipped = gunzip(body) {
                        body = unzipped
                    }
                    payload = body
                }
            }
        }

        var eventID: UInt64 = 0
        var text = ""
        var audio = Data()
        var errorMsg = ""

        for field in decodeProtoFields(payload) {
            switch (field.fieldNo, field.value) {
            case (2, .varint(let v)):
                eventID = v
            case (4, .bytes(let b)):
                audio = b
            case (5, .bytes(let b)):
                text = String(decoding: b, as: UTF8.self)
            case (1, .bytes(let meta)):
                for mf in decodeProtoFields(meta) {
                    if (mf.fieldNo == 3 || mf.fieldNo == 4), case .bytes(let mb) = mf.value {
                        let candidate = String(decoding: mb, as: UTF8.self)
                        if !candidate.isEmpty && errorMsg.isEmpty {
                            errorMsg = candidate
                        }
                    }
                }
            default:
                break
            }
        }

        return ParsedServerFrame(eventID: eventID, text: text, audio: audio, error: errorMsg)
    }
}

public final class DoubaoASTTranslateClient: NSObject, RealtimeTranslateClient, URLSessionWebSocketDelegate, @unchecked Sendable {
    public typealias EventHandler = @Sendable (RealtimeTranslateEvent) -> Void

    private let lock = NSLock()
    private let track: SpeakerTrack
    private let onEvent: EventHandler

    private var urlSession: URLSession?
    private var webSocketTask: URLSessionWebSocketTask?
    private var options: RealtimeSessionOptions?

    private var isStopped = true
    private var isReady = false
    private var sessionID = ""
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
        let appKey = options.credentials.doubaoAppKey.trimmingCharacters(in: .whitespacesAndNewlines)
        let accessKey = options.credentials.doubaoAccessKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !appKey.isEmpty, !accessKey.isEmpty else {
            onEvent(.stateChanged(.error("请先填写火山引擎 App Key 与 Access Key。")))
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
        let sid = sessionID
        let rTask = receiveTask
        let pTask = pingTask
        let recTask = reconnectTask
        webSocketTask = nil
        urlSession = nil
        sessionID = ""
        receiveTask = nil
        pingTask = nil
        reconnectTask = nil
        lock.unlock()

        rTask?.cancel()
        pTask?.cancel()
        recTask?.cancel()
        if let ws, !sid.isEmpty {
            let fin = DoubaoASTProtocol.buildFinishSessionPayload(sessionID: sid)
            ws.send(.data(fin)) { _ in }
        }
        ws?.cancel(with: .normalClosure, reason: nil)
        session?.invalidateAndCancel()
        onEvent(.stateChanged(.idle))
    }

    public func sendAudioChunk(_ pcm16kMono: Data) {
        lock.lock()
        guard !isStopped, isReady, let ws = webSocketTask, !sessionID.isEmpty else {
            lock.unlock()
            return
        }
        let sid = sessionID
        lock.unlock()

        let payload = DoubaoASTProtocol.buildAudioChunkPayload(sessionID: sid, pcm16kMono: pcm16kMono)
        ws.send(.data(payload)) { _ in }
    }

    // MARK: - Connection Test

    public static func testConnection(
        config: LiveSubConfiguration,
        credentials: ProviderCredentials
    ) async -> Result<String, Error> {
        let appKey = credentials.doubaoAppKey.trimmingCharacters(in: .whitespacesAndNewlines)
        let accessKey = credentials.doubaoAccessKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !appKey.isEmpty, !accessKey.isEmpty else {
            return .failure(NSError(domain: "LiveSub", code: -1, userInfo: [
                NSLocalizedDescriptionKey: "请先填写火山引擎 App Key 与 Access Key。"
            ]))
        }
        let rawURL = config.doubaoWSURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: rawURL.isEmpty ? DoubaoASTProtocol.defaultURL : rawURL) else {
            return .failure(NSError(domain: "LiveSub", code: -2, userInfo: [
                NSLocalizedDescriptionKey: "火山引擎 WebSocket 地址无效。"
            ]))
        }

        let sessionCfg = URLSessionConfiguration.default
        sessionCfg.timeoutIntervalForRequest = 12
        let session = URLSession(configuration: sessionCfg)
        defer { session.invalidateAndCancel() }

        var req = URLRequest(url: url)
        for (k, v) in DoubaoASTProtocol.buildHeaders(config: config, credentials: credentials) {
            req.setValue(v, forHTTPHeaderField: k)
        }

        let ws = session.webSocketTask(with: req)
        ws.resume()
        defer { ws.cancel(with: .normalClosure, reason: nil) }

        do {
            let sid = UUID().uuidString.lowercased()
            let startPB = DoubaoASTProtocol.buildStartSessionPayload(
                sessionID: sid,
                targetLanguage: config.remoteTargetLanguage,
                mode: config.doubaoMode
            )
            try await ws.send(.data(startPB))

            let message = try await withThrowingTaskGroup(of: URLSessionWebSocketTask.Message.self) { group in
                group.addTask { try await ws.receive() }
                group.addTask {
                    try await Task.sleep(for: .seconds(12))
                    throw NSError(domain: "LiveSub", code: -3, userInfo: [
                        NSLocalizedDescriptionKey: "火山引擎连接超时（12秒），请检查网络与凭证。"
                    ])
                }
                guard let first = try await group.next() else {
                    throw NSError(domain: "LiveSub", code: -4, userInfo: [NSLocalizedDescriptionKey: "未收到服务端响应"])
                }
                group.cancelAll()
                return first
            }

            if case .data(let raw) = message {
                let parsed = DoubaoASTProtocol.parseServerFrame(raw)
                if parsed.eventID == DoubaoASTProtocol.evtSessionFailed {
                    return .failure(NSError(domain: "LiveSub", code: -5, userInfo: [
                        NSLocalizedDescriptionKey: "火山引擎拒绝：\(parsed.error.isEmpty ? "请检查 Resource-ID 与权限" : parsed.error)"
                    ]))
                }
            }
            return .success("连接成功！火山引擎豆包同声传译 2.0 握手通过。")
        } catch {
            return .failure(NSError(domain: "LiveSub", code: -6, userInfo: [
                NSLocalizedDescriptionKey: "火山引擎连接失败：\(error.localizedDescription)"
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
        let sid = UUID().uuidString.lowercased()
        self.sessionID = sid
        lock.unlock()

        let rawURL = currentOptions.config.doubaoWSURL.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let url = URL(string: rawURL.isEmpty ? DoubaoASTProtocol.defaultURL : rawURL) else {
            onEvent(.stateChanged(.error("火山引擎 WebSocket 地址无效")))
            return
        }

        if isReconnect {
            onEvent(.stateChanged(.reconnecting(attempt: max(1, attempt), reason: "恢复豆包 2.0 连接")))
        } else {
            onEvent(.stateChanged(.connecting))
        }

        let sessionCfg = URLSessionConfiguration.default
        sessionCfg.waitsForConnectivity = false
        sessionCfg.timeoutIntervalForRequest = 20
        sessionCfg.timeoutIntervalForResource = 0

        let session = URLSession(configuration: sessionCfg, delegate: self, delegateQueue: nil)
        var req = URLRequest(url: url)
        for (k, v) in DoubaoASTProtocol.buildHeaders(config: currentOptions.config, credentials: currentOptions.credentials) {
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

        let mode = currentOptions.wantAudioOutput ? currentOptions.config.doubaoMode : "s2t"
        let startPB = DoubaoASTProtocol.buildStartSessionPayload(
            sessionID: sid,
            targetLanguage: currentOptions.targetLanguage,
            mode: mode
        )
        task.send(.data(startPB)) { [weak self] error in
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
                LiveSubLogger.log("Doubao-\(self.track.rawValue)", "StartSession sent -> LIVE")
                self.onEvent(.stateChanged(.live))
            }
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
                    if case .data(let raw) = message {
                        self.handleBinaryFrame(raw)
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

    private func handleBinaryFrame(_ raw: Data) {
        let parsed = DoubaoASTProtocol.parseServerFrame(raw)
        switch parsed.eventID {
        case DoubaoASTProtocol.evtSourceSubtitleResponse:
            if !parsed.text.isEmpty {
                onEvent(.inputTranscript(text: parsed.text, languageCode: nil, isInterim: false))
            }
        case DoubaoASTProtocol.evtTranslationSubtitleResponse:
            if !parsed.text.isEmpty {
                onEvent(.outputTranscript(text: parsed.text, languageCode: nil))
            }
        case DoubaoASTProtocol.evtTTSResponse:
            if !parsed.audio.isEmpty {
                onEvent(.translatedAudioPCM24k(parsed.audio))
            }
        case DoubaoASTProtocol.evtSessionFailed:
            let err = parsed.error.isEmpty ? "请检查 Resource-ID 与权限" : parsed.error
            onEvent(.stateChanged(.error("豆包同传会话失败：\(err)")))
        default:
            break
        }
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
        let isAuthError = lower.contains("401") || lower.contains("403") || closeCode == .policyViolation
        if isAuthError {
            isStopped = true
            lock.unlock()
            oldWS?.cancel(with: .normalClosure, reason: nil)
            oldSession?.invalidateAndCancel()
            onEvent(.stateChanged(.error("火山引擎鉴权失败：\(detail)")))
            return
        }

        reconnectAttempt += 1
        let attempt = reconnectAttempt
        if attempt > 8 {
            isStopped = true
            lock.unlock()
            oldWS?.cancel(with: .normalClosure, reason: nil)
            oldSession?.invalidateAndCancel()
            onEvent(.stateChanged(.error("豆包 2.0 多次重连失败：\(detail)")))
            return
        }
        lock.unlock()

        oldWS?.cancel(with: .normalClosure, reason: nil)
        oldSession?.invalidateAndCancel()
        LiveSubLogger.log("Doubao-\(track.rawValue)", "ws error (attempt \(attempt)): \(detail)")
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
