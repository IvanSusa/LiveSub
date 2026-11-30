import AVFoundation
import Foundation

/// Real-time English TTS output engine for the local speaker ("我": Chinese -> English voice).
/// Supports three seamless backends routed to any chosen macOS audio output device:
/// 1. Gemini Native 24 kHz streaming translated speech (jitter-buffered ~0.4 s latency, zero extra cost)
/// 2. macOS built-in neural/system voice via `/usr/bin/say` direct 24 kHz PCM synthesis (zero choppiness, offline)
/// 3. Installed local Kokoro-82M CLI (Memo plugin, 28 neural EN voices)
public final class LocalEnglishTTSEngine: @unchecked Sendable {
    public struct Settings: Sendable, Equatable {
        public let enabled: Bool
        public let mode: LocalTTSEngineMode
        public let outputDeviceUID: String
        public let volume: Double
        public let speechRate: Double
        public let systemVoiceID: String
        public let kokoroVoiceID: String
        public let apiKey: String
        public let myVoiceID: String
        public let targetLanguageBCP47: String

        public init(
            enabled: Bool,
            mode: LocalTTSEngineMode,
            outputDeviceUID: String,
            volume: Double,
            speechRate: Double,
            systemVoiceID: String,
            kokoroVoiceID: String,
            apiKey: String = "",
            myVoiceID: String = "",
            targetLanguageBCP47: String = "en-US"
        ) {
            self.enabled = enabled
            self.mode = mode
            self.outputDeviceUID = outputDeviceUID
            self.volume = volume
            self.speechRate = speechRate
            self.systemVoiceID = systemVoiceID
            self.kokoroVoiceID = kokoroVoiceID
            self.apiKey = apiKey
            self.myVoiceID = myVoiceID
            self.targetLanguageBCP47 = targetLanguageBCP47
        }
    }

    private let lock = NSLock()
    private let player = PCM24kStreamPlayer(prebufferMs: 260, coalesceMs: 120)
    private let synthQueue = DispatchQueue(label: "com.ivan.LiveSub.localTTS", qos: .userInitiated)

    private var settings = Settings(
        enabled: false,
        mode: .geminiNative,
        outputDeviceUID: "",
        volume: 0.9,
        speechRate: 1.05,
        systemVoiceID: "com.apple.voice.compact.en-US.Samantha",
        kokoroVoiceID: "af_heart"
    )
    private var kokoroInstallation: KokoroInstallation?
    private var pendingTextBuffer: String = ""
    private var activeProcess: Process?
    private var onSpeakingChanged: (@Sendable (Bool) -> Void)?
    /// Chain of in-flight replicated-voice syntheses: requests run in parallel, playback stays in order.
    private var myVoiceChainTail: Task<Void, Never>?
    private var myVoiceGeneration = 0

    public init() {
        self.kokoroInstallation = LocalTTSCatalog.detectKokoroInstallation()
        self.player.setActivityHandler { [weak self] isPlaying in
            let cb = self?.lock.withLock { self?.onSpeakingChanged }
            cb?(isPlaying)
        }
    }

    deinit {
        stop()
    }

    public var detectedKokoro: KokoroInstallation? {
        lock.withLock { kokoroInstallation }
    }

    public var isActivelySpeaking: Bool {
        player.isActivelyPlaying
    }

    /// Seconds since TTS last produced audible sound on the speaker (`.infinity` if never).
    public var secondsSinceAudibleOutput: TimeInterval {
        player.secondsSinceAudibleOutput
    }

    /// Defers TTS playback (queued audio is kept) while the user is talking.
    public func holdPlayback(for seconds: TimeInterval) {
        player.holdPlayback(for: seconds)
    }

    public func setSpeakingStateHandler(_ handler: (@Sendable (Bool) -> Void)?) {
        lock.withLock {
            self.onSpeakingChanged = handler
        }
    }

    public func apply(settings newSettings: Settings) {
        let shouldResetText: Bool = lock.withLock {
            let changedMode = (self.settings.mode != newSettings.mode) || (!newSettings.enabled)
            self.settings = newSettings
            if changedMode {
                self.pendingTextBuffer = ""
            }
            return changedMode
        }
        if shouldResetText {
            cancelPendingProcesses()
        }
        player.setEnabled(
            newSettings.enabled,
            volume: newSettings.volume,
            outputDeviceUID: newSettings.outputDeviceUID
        )
    }

    /// Streams raw 24 kHz Int16 PCM directly from Gemini Live Translate's `local` track through the jitter buffer.
    public func handleGeminiNativePCM24k(_ pcmData: Data) {
        let shouldPlay = lock.withLock {
            settings.enabled && settings.mode == .geminiNative
        }
        guard shouldPlay else { return }
        player.enqueuePCM24kInt16(pcmData)
    }

    /// Streams incremental translated text fragments (e.g. English) from Gemini's `outputTranscription`.
    /// For local TTS modes (`macOSSystem` / `localKokoro`), flushes complete sentences cleanly onto a serial queue.
    public func handleTranslatedTextFragment(_ fragment: String) {
        let (active, mode) = lock.withLock { (settings.enabled, settings.mode) }
        guard active, mode != .geminiNative else { return }

        let sentencesToSpeak: [String] = lock.withLock {
            pendingTextBuffer = TranscriptAccumulator.mergeFragment(existing: pendingTextBuffer, incoming: fragment)
            return extractReadyClausesLocked(forceFlush: false)
        }

        for sentence in sentencesToSpeak {
            speakText(sentence, mode: mode)
        }
    }

    /// Flushes any trailing audio (Gemini jitter tail) or trailing text (local TTS) when a turn completes.
    public func finishTurn() {
        let (active, mode, remaining) = lock.withLock { () -> (Bool, LocalTTSEngineMode, [String]) in
            guard settings.enabled else {
                pendingTextBuffer = ""
                return (false, settings.mode, [])
            }
            if settings.mode == .geminiNative {
                return (true, .geminiNative, [])
            }
            return (true, settings.mode, extractReadyClausesLocked(forceFlush: true))
        }
        guard active else { return }

        if mode == .geminiNative {
            player.flushStreamTail()
        } else {
            for sentence in remaining {
                speakText(sentence, mode: mode)
            }
        }
    }

    /// Plays a short English test phrase using the currently selected local TTS settings.
    public func speakTestSample(
        using testSettings: Settings,
        text: String = "Hello everyone, this is my real-time English translation voice."
    ) -> String {
        player.setEnabled(
            true,
            volume: testSettings.volume,
            outputDeviceUID: testSettings.outputDeviceUID
        )
        lock.withLock {
            self.settings = testSettings
        }

        switch testSettings.mode {
        case .geminiNative:
            speakWithMacOSSay(text: text, settings: testSettings)
            return "已向所选输出设备播放试听（开会时将使用平滑缓冲的 Gemini 24kHz 原生英文语音）。"
        case .geminiMyVoice:
            guard !testSettings.myVoiceID.isEmpty else {
                return "还没有生成「我的音色」，请先在下方录制并生成。"
            }
            speakWithMyVoice(text: text, settings: testSettings)
            return "正在用你的复刻音色合成试听（约 1–2 秒）…"
        case .macOSSystem:
            speakWithMacOSSay(text: text, settings: testSettings)
            return "正在通过 macOS 本地语音流畅试听…"
        case .localKokoro:
            guard detectedKokoro != nil else {
                return "未在本机找到 Kokoro 安装目录（Memo/plugins/memo-extension-kokoro）。"
            }
            speakWithKokoroCLI(text: text, settings: testSettings)
            return "已提交至本机 Kokoro-82M 合成试听（冷启动模型约需 15~25 秒）…"
        }
    }

    public func stop() {
        lock.withLock {
            pendingTextBuffer = ""
            myVoiceGeneration += 1
            myVoiceChainTail = nil
        }
        cancelPendingProcesses()
        player.stop()
    }

    public func flushPlayback() {
        lock.withLock {
            pendingTextBuffer = ""
            myVoiceGeneration += 1
            myVoiceChainTail = nil
        }
        player.flush()
    }

    // MARK: - Clause Segmentation & Sanitization

    /// Cleans a translated clause before sending to generative TTS (`gemini-3.8-flash-tts`):
    /// 1. Strips hesitation fillers ("uh", "um", "er") that destabilize cross-lingual voice replication.
    /// 2. Converts trailing open punctuation (`,` `;` `:` `—` `...`) into a clean terminal `.` so the
    ///    neural TTS receives an unambiguous end-of-utterance stop instead of hallucinating continuation speech.
    /// 3. Drops empty or filler-only fragments.
    public static func sanitizeClauseForTTS(_ raw: String) -> String? {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return nil }

        // Remove English hesitation fillers (standalone or comma-delimited)
        if let regex = try? NSRegularExpression(
            pattern: #"(?i)(?:^|[\s,])(?:uh|um|erm|er|ah)(?:[,\s]+|$)"#,
            options: []
        ) {
            let nsRange = NSRange(text.startIndex..., in: text)
            text = regex.stringByReplacingMatches(in: text, range: nsRange, withTemplate: " ")
        }

        // Collapse whitespace and trim leading stray punctuation
        text = text.replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
        while let first = text.first, ",;:.，；：。-—".contains(first) {
            text.removeFirst()
            text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        guard !text.isEmpty else { return nil }

        // Must contain at least one letter or digit (skip pure punctuation / noise)
        let alnumCount = text.unicodeScalars.filter { CharacterSet.alphanumerics.contains($0) }.count
        guard alnumCount >= 2 else { return nil }

        // Replace trailing open punctuation with a crisp terminal period so neural TTS stops cleanly
        while let last = text.last, ",;:-—，；：、…".contains(last) {
            text.removeLast()
            text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        }
        guard !text.isEmpty else { return nil }
        if let last = text.last, !".!?。！？".contains(last) {
            text.append(".")
        }
        return text
    }

    private func extractReadyClausesLocked(forceFlush: Bool) -> [String] {
        var ready: [String] = []
        let boundaries: Set<Character> = [".", "!", "?", ";", "。", "！", "？", "；"]

        while true {
            if let splitIdx = pendingTextBuffer.firstIndex(where: { boundaries.contains($0) }) {
                let endIdx = pendingTextBuffer.index(after: splitIdx)
                let clause = String(pendingTextBuffer[..<endIdx]).trimmingCharacters(in: .whitespacesAndNewlines)
                pendingTextBuffer = String(pendingTextBuffer[endIdx...]).trimmingCharacters(in: .whitespaces)
                if let clean = Self.sanitizeClauseForTTS(clause) {
                    ready.append(clean)
                }
            } else if pendingTextBuffer.count >= 85,
                      let commaIdx = pendingTextBuffer.lastIndex(of: ",") {
                let endIdx = pendingTextBuffer.index(after: commaIdx)
                let clause = String(pendingTextBuffer[..<endIdx]).trimmingCharacters(in: .whitespacesAndNewlines)
                pendingTextBuffer = String(pendingTextBuffer[endIdx...]).trimmingCharacters(in: .whitespaces)
                if let clean = Self.sanitizeClauseForTTS(clause) {
                    ready.append(clean)
                }
            } else {
                break
            }
        }

        if forceFlush {
            let tail = pendingTextBuffer.trimmingCharacters(in: .whitespacesAndNewlines)
            pendingTextBuffer = ""
            if let clean = Self.sanitizeClauseForTTS(tail) {
                ready.append(clean)
            }
        }
        return ready
    }

    // MARK: - Synthesis Backends

    private func speakText(_ text: String, mode: LocalTTSEngineMode) {
        let current = lock.withLock { settings }
        switch mode {
        case .geminiNative:
            break
        case .geminiMyVoice:
            speakWithMyVoice(text: text, settings: current)
        case .macOSSystem:
            speakWithMacOSSay(text: text, settings: current)
        case .localKokoro:
            speakWithKokoroCLI(text: text, settings: current)
        }
    }

    /// Synthesizes `text` with the user's Gemini replicated voice. Requests start immediately (parallel)
    /// but audio is enqueued strictly in sentence order. Includes an audio-duration hallucination guard
    /// so cross-lingual runaway generations (e.g. a Chinese-cloned voice lapsing into 20s of Chinese)
    /// are caught, retried once, and never played aloud.
    private func speakWithMyVoice(text: String, settings: Settings) {
        guard !settings.myVoiceID.isEmpty, !settings.apiKey.isEmpty else {
            LiveSubLogger.log("MyVoice", "No replicated voice configured -> falling back to macOS voice")
            speakWithMacOSSay(text: text, settings: settings)
            return
        }
        let cleanText = Self.sanitizeClauseForTTS(text) ?? text
        let maxSeconds = GeminiVoiceService.maxExpectedDurationSeconds(for: cleanText)
        let langCode = settings.targetLanguageBCP47
        let primaryStyle = langCode.hasPrefix("en")
            ? "clear, natural, concise spoken English"
            : "clear, natural, concise spoken delivery"

        let player = self.player
        let (previous, generation) = lock.withLock { (myVoiceChainTail, myVoiceGeneration) }
        let synthTask = Task.detached(priority: .userInitiated) { () -> SynthesizedAudio? in
            for attempt in 1...2 {
                let style = attempt == 1
                    ? primaryStyle
                    : "strictly verbatim, concise spoken \(langCode.hasPrefix("en") ? "English" : "speech"), stop immediately at the final word"
                do {
                    let audio = try await GeminiVoiceService.synthesize(
                        apiKey: settings.apiKey,
                        voiceID: settings.myVoiceID,
                        text: cleanText,
                        languageCode: langCode,
                        style: style
                    )
                    let dur = GeminiVoiceService.audioDurationSeconds(audio) ?? 0
                    if dur > maxSeconds {
                        LiveSubLogger.log(
                            "MyVoice",
                            String(
                                format: "HALLUCINATION guard attempt=%d dur=%.1fs > max=%.1fs lang=%@ text='%@'",
                                attempt, dur, maxSeconds, langCode, cleanText
                            )
                        )
                        continue
                    }
                    LiveSubLogger.log(
                        "MyVoice",
                        String(format: "synth ok dur=%.1fs (max %.1fs) lang=%@ text='%@'", dur, maxSeconds, langCode, cleanText)
                    )
                    return audio
                } catch {
                    LiveSubLogger.log("MyVoice", "synthesize failed (attempt \(attempt)): \(error.localizedDescription)")
                    return nil
                }
            }
            LiveSubLogger.log("MyVoice", "dropped runaway clip after 2 attempts for text='\(cleanText)'")
            return nil
        }
        let chained = Task.detached(priority: .userInitiated) { [weak self] in
            await previous?.value
            let maybeAudio = await synthTask.value
            guard let self, self.lock.withLock({ self.myVoiceGeneration == generation }) else { return }
            guard let audio = maybeAudio else {
                // Keep the meeting moving cleanly with macOS system voice for this single runaway/failed clause
                self.speakWithMacOSSay(text: cleanText, settings: settings)
                return
            }
            switch audio {
            case .wav(let data):
                let url = FileManager.default.temporaryDirectory
                    .appendingPathComponent("livesub-myvoice-\(UUID().uuidString).wav")
                do {
                    try data.write(to: url)
                    player.enqueueAudioFile(at: url)
                } catch {}
                try? FileManager.default.removeItem(at: url)
            case .pcm24k(let data):
                player.enqueuePCM24kInt16(data)
                player.flushStreamTail()
            }
        }
        lock.withLock { myVoiceChainTail = chained }
    }

    /// Synthesizes one complete, click-free 24 kHz Int16 PCM CAF file via macOS `/usr/bin/say`
    /// and plays it through PCM24kStreamPlayer onto the exact selected CoreAudio output device.
    private func speakWithMacOSSay(text: String, settings: Settings) {
        let voiceName = resolveMacOSVoiceName(forIdentifier: settings.systemVoiceID)
        let wordsPerMinute = Int((180.0 * max(0.75, min(1.45, settings.speechRate))).rounded())

        synthQueue.async { [weak self] in
            guard let self else { return }
            let tempURL = FileManager.default.temporaryDirectory
                .appendingPathComponent("livesub-say-\(UUID().uuidString).caf")
            defer { try? FileManager.default.removeItem(at: tempURL) }

            let proc = Process()
            proc.executableURL = URL(fileURLWithPath: "/usr/bin/say")
            proc.arguments = [
                "-v", voiceName,
                "-r", "\(wordsPerMinute)",
                "-o", tempURL.path,
                "--data-format=LEI16@24000",
                text
            ]
            proc.standardOutput = Pipe()
            proc.standardError = Pipe()

            self.lock.withLock { self.activeProcess = proc }
            defer {
                self.lock.withLock {
                    if self.activeProcess === proc { self.activeProcess = nil }
                }
            }

            do {
                try proc.run()
                proc.waitUntilExit()
                if proc.terminationStatus == 0, FileManager.default.fileExists(atPath: tempURL.path) {
                    self.player.enqueueAudioFile(at: tempURL)
                }
            } catch {
                return
            }
        }
    }

    private func resolveMacOSVoiceName(forIdentifier identifier: String) -> String {
        if let voice = AVSpeechSynthesisVoice(identifier: identifier) {
            return voice.name
        }
        return "Samantha"
    }

    private func speakWithKokoroCLI(text: String, settings: Settings) {
        guard let install = detectedKokoro else {
            speakWithMacOSSay(text: text, settings: settings)
            return
        }

        synthQueue.async { [weak self] in
            guard let self else { return }
            let tempURL = FileManager.default.temporaryDirectory
                .appendingPathComponent("livesub-kokoro-\(UUID().uuidString).wav")
            defer { try? FileManager.default.removeItem(at: tempURL) }

            let voiceFile = install.voicesDirectory.appendingPathComponent("\(settings.kokoroVoiceID).pt")
            let langCode = settings.kokoroVoiceID.hasPrefix("b") ? "b" : "a"

            let proc = Process()
            proc.executableURL = install.cliPath
            proc.currentDirectoryURL = install.rootDirectory
            proc.arguments = [
                "--local_model", install.modelPath.path,
                "--local_config", install.configPath.path,
                "--local_voice", voiceFile.path,
                "--language", langCode,
                "--speed", String(format: "%.2f", max(0.7, min(1.4, settings.speechRate))),
                "--device", "cpu",
                "--text", text,
                "--output_file", tempURL.path
            ]
            proc.standardOutput = Pipe()
            proc.standardError = Pipe()

            self.lock.withLock { self.activeProcess = proc }
            defer {
                self.lock.withLock {
                    if self.activeProcess === proc { self.activeProcess = nil }
                }
            }

            do {
                try proc.run()
                proc.waitUntilExit()
                if proc.terminationStatus == 0, FileManager.default.fileExists(atPath: tempURL.path) {
                    self.player.enqueueWAVFile(at: tempURL)
                }
            } catch {
                self.speakWithMacOSSay(text: text, settings: settings)
            }
        }
    }

    private func cancelPendingProcesses() {
        let proc = lock.withLock { () -> Process? in
            let p = activeProcess
            activeProcess = nil
            return p
        }
        if let proc, proc.isRunning {
            proc.terminate()
        }
    }
}
