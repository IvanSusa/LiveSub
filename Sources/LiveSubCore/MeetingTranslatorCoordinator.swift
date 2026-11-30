import AppKit
import AVFoundation
import Foundation
import Observation

/// Central coordinator binding dual-track macOS audio capture (System Tap + Microphone)
/// to dual Gemini Live Translate streaming sessions, on-device remote speaker diarization,
/// real-time local-to-English TTS output routing, and live bilingual subtitle presentation.
@MainActor
@Observable
public final class MeetingTranslatorCoordinator {
    public var config: LiveSubConfiguration {
        didSet {
            ConfigurationStore.save(config)
            applyLiveConfigDelta(oldValue: oldValue, newValue: config)
        }
    }

    public var apiKey: String {
        didSet {
            KeychainStore.saveSecret(apiKey, for: .geminiAPIKey)
        }
    }

    public var qwenAPIKey: String {
        didSet {
            KeychainStore.saveSecret(qwenAPIKey, for: .qwenAPIKey)
        }
    }

    public var openaiAPIKey: String {
        didSet {
            KeychainStore.saveSecret(openaiAPIKey, for: .openaiAPIKey)
        }
    }

    public var doubaoAppKey: String {
        didSet {
            KeychainStore.saveSecret(doubaoAppKey, for: .doubaoAppKey)
        }
    }

    public var doubaoAccessKey: String {
        didSet {
            KeychainStore.saveSecret(doubaoAccessKey, for: .doubaoAccessKey)
        }
    }

    public var customAPIKey: String {
        didSet {
            KeychainStore.saveSecret(customAPIKey, for: .customAPIKey)
        }
    }

    public var providerCredentials: ProviderCredentials {
        ProviderCredentials(
            geminiAPIKey: apiKey,
            qwenAPIKey: qwenAPIKey,
            openaiAPIKey: openaiAPIKey,
            doubaoAppKey: doubaoAppKey,
            doubaoAccessKey: doubaoAccessKey,
            customAPIKey: customAPIKey
        )
    }

    public func hasCredentials(for provider: TranslationProviderID) -> Bool {
        providerCredentials.hasCredentials(for: provider, config: config)
    }

    public var hasActiveProviderCredentials: Bool {
        hasCredentials(for: config.provider)
    }

    public var missingCredentialsMessage: String? {
        providerCredentials.missingMessage(for: config.provider, config: config)
    }

    public func testActiveProviderConnection() async -> Result<String, Error> {
        await RealtimeTranslateProviderFactory.testConnection(
            config: config,
            credentials: providerCredentials
        )
    }

    public private(set) var isSessionRunning: Bool = false
    public private(set) var remoteState: TrackConnectionState = .idle
    public private(set) var localState: TrackConnectionState = .idle
    public private(set) var remoteAudioLevel: Float = 0
    public private(set) var remoteSpeaking: Bool = false
    public private(set) var localAudioLevel: Float = 0
    public private(set) var localSpeaking: Bool = false
    public private(set) var isLocalTTSSpeaking: Bool = false
    public private(set) var lastBannerError: String?
    public private(set) var elapsedSeconds: Int = 0
    public private(set) var runningApps: [RunningAudioApp] = []
    public private(set) var inputDevices: [AudioInputDevice] = []
    public private(set) var outputDevices: [AudioOutputDevice] = []
    public private(set) var systemEnglishVoices: [LocalVoiceOption] = []
    public private(set) var kokoroInstallation: KokoroInstallation?
    public private(set) var headphonesDetected: Bool = false

    // MARK: Voice replication ("我的音色") state
    public enum VoiceSampleKind: String, Sendable {
        case reference
        case consent
    }
    public private(set) var recordingSampleKind: VoiceSampleKind?
    public private(set) var recordingLevel: Float = 0
    public private(set) var recordingSeconds: Double = 0
    public private(set) var referenceSampleSeconds: Double = 0
    public private(set) var consentSampleSeconds: Double = 0
    public private(set) var voiceCloneBusy = false
    public private(set) var voiceCloneMessage: String?
    public private(set) var voiceCloneSucceeded = false
    public var consentLanguage: GeminiVoiceService.ConsentLanguage = .zhCN
    private let sampleRecorder = VoiceSampleRecorder()
    private var recordingTimerTask: Task<Void, Never>?
    private var samplePreviewSound: NSSound?

    public private(set) var allSegments: [SubtitleSegment] = []
    public private(set) var hudVisibleStartIndex: Int = 0
    public private(set) var customSpeakerNames: [String: String] = [:]
    public private(set) var detectedRemoteSpeakerCount: Int = 0
    public private(set) var activeRemoteSpeakerLabel: String = "对方"

    private var activeRemoteSpeakerID: String = SpeakerTrack.remote.rawValue
    private var activeRemoteColorIndex: Int = 0
    private var seenRemoteSpeakerIDs: Set<String> = []

    private let echoGate = EchoBargeInGate()
    private let echoLoopGuard = EchoLoopGuard()
    private var lastTTSSpokenEndUptime: TimeInterval = 0
    private var suppressCurrentLocalTurnTTS = false
    private var lastLoopResetUptime: TimeInterval = 0
    private var accumulator = TranscriptAccumulator()
    private let systemCapture = SystemAudioTapCapture()
    private let remoteDeviceCapture = MicrophoneCapture()
    private let micCapture = MicrophoneCapture()
    private let remoteAudioPlayer = PCM24kStreamPlayer()
    private let localTTSEngine = LocalEnglishTTSEngine()
    private let remoteDiarizer = RemoteSpeakerDiarizer()

    private var remoteClient: (any RealtimeTranslateClient)?
    private var localClient: (any RealtimeTranslateClient)?
    private var timerTask: Task<Void, Never>?

    public init() {
        self.config = ConfigurationStore.load()
        let creds = KeychainStore.loadAllCredentials()
        self.apiKey = creds.geminiAPIKey
        self.qwenAPIKey = creds.qwenAPIKey
        self.openaiAPIKey = creds.openaiAPIKey
        self.doubaoAppKey = creds.doubaoAppKey
        self.doubaoAccessKey = creds.doubaoAccessKey
        self.customAPIKey = creds.customAPIKey
        self.runningApps = SystemAudioProcessCatalog.runningApps()
        self.inputDevices = LocalTTSCatalog.inputDevices()
        self.outputDevices = LocalTTSCatalog.outputDevices()
        self.systemEnglishVoices = LocalTTSCatalog.systemEnglishVoices()
        self.kokoroInstallation = localTTSEngine.detectedKokoro
        self.headphonesDetected = LocalTTSCatalog.isLikelyHeadphones(outputUID: config.localTTSOutputDeviceUID)

        // Pick a valid default voice ID if saved one isn't present on this Mac
        if !systemEnglishVoices.contains(where: { $0.id == config.localTTSVoiceID }),
           let firstVoice = systemEnglishVoices.first {
            config.localTTSVoiceID = firstVoice.id
        }

        self.systemCapture.updateGate(
            enabled: config.silenceGateEnabled,
            thresholdDB: config.silenceThresholdDB
        )
        self.remoteDeviceCapture.updateGate(
            enabled: config.silenceGateEnabled,
            thresholdDB: config.silenceThresholdDB
        )
        self.micCapture.updateGate(
            enabled: config.silenceGateEnabled,
            thresholdDB: config.silenceThresholdDB
        )
        self.remoteDiarizer.updateSensitivity(config.speakerSensitivity)
        self.echoGate.setMode(Self.gateMode(for: config.localTTSDuplexMode))
        self.refreshSampleDurations()

        self.localTTSEngine.setSpeakingStateHandler { [weak self] speaking in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.isLocalTTSSpeaking = speaking
                if !speaking {
                    self.lastTTSSpokenEndUptime = ProcessInfo.processInfo.systemUptime
                }
            }
        }
    }

    private static func gateMode(for duplex: LocalTTSDuplexMode) -> EchoBargeInGate.Mode {
        switch duplex {
        case .fullDuplexSmart: return .smartTurnTaking
        case .fullDuplexPure: return .pureFullDuplex
        case .halfDuplexMuteMic: return .halfDuplex
        }
    }

    /// True while our own TTS is audible on the speaker or its echo may still reach the mic.
    private var isLocalTTSRecentlyAudible: Bool {
        localTTSEngine.secondsSinceAudibleOutput < 3.0
    }

    public var hudSegments: [SubtitleSegment] {
        let clampedStart = max(0, min(hudVisibleStartIndex, allSegments.count))
        let visibleSlice = allSegments.dropFirst(clampedStart)
        let count = max(1, min(6, config.maxVisibleSegments))
        return Array(visibleSlice.suffix(count))
    }

    public var hasHiddenHistoryOnHUD: Bool {
        hudVisibleStartIndex > 0 && hudSegments.isEmpty && !allSegments.isEmpty
    }

    public var overallStatusLabel: String {
        if !isSessionRunning { return "待机" }
        if case .error(let msg) = remoteState, config.remoteEnabled { return "对方轨道异常: \(msg)" }
        if case .error(let msg) = localState, config.localEnabled { return "麦克风异常: \(msg)" }
        if remoteState == .live || localState == .live { return "实时同传中" }
        if case .reconnecting = remoteState { return "重连中…" }
        if case .reconnecting = localState { return "重连中…" }
        return "正在连接…"
    }

    public var formattedDuration: String {
        let hrs = elapsedSeconds / 3600
        let mins = (elapsedSeconds % 3600) / 60
        let secs = elapsedSeconds % 60
        if hrs > 0 {
            return String(format: "%d:%02d:%02d", hrs, mins, secs)
        }
        return String(format: "%02d:%02d", mins, secs)
    }

    // MARK: - Continuous interpretation (同传)

    /// Continuous simultaneous interpretation: mic always open, translation plays continuously (needs headphones).
    public var isContinuousInterpretation: Bool {
        config.localTTSDuplexMode == .fullDuplexPure
    }

    public func setContinuousInterpretation(_ on: Bool) {
        headphonesDetected = LocalTTSCatalog.isLikelyHeadphones(outputUID: config.localTTSOutputDeviceUID)
        config.localTTSDuplexMode = on ? .fullDuplexPure : .fullDuplexSmart
        if on && !config.localTTSEnabled {
            config.localTTSEnabled = true
        }
    }

    // MARK: - Voice replication (我的音色)

    public static var voiceSamplesDirectory: URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask).first
            ?? FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support")
        return base.appendingPathComponent("LiveSub/VoiceSamples", isDirectory: true)
    }

    public func sampleURL(_ kind: VoiceSampleKind) -> URL {
        Self.voiceSamplesDirectory.appendingPathComponent("\(kind.rawValue).wav")
    }

    private func refreshSampleDurations() {
        func duration(_ url: URL) -> Double {
            guard let f = try? AVAudioFile(forReading: url) else { return 0 }
            return Double(f.length) / max(1, f.processingFormat.sampleRate)
        }
        referenceSampleSeconds = duration(sampleURL(.reference))
        consentSampleSeconds = duration(sampleURL(.consent))
    }

    public func startSampleRecording(_ kind: VoiceSampleKind) {
        guard recordingSampleKind == nil else { return }
        let stoppedRunningSession = isSessionRunning
        if stoppedRunningSession {
            LiveSubLogger.log("VoiceSample", "auto-stopping active translation session before recording \(kind.rawValue)")
            stopSession()
        }

        let url = sampleURL(kind)
        let uid = config.localInputDeviceUID
        recordingSampleKind = kind
        recordingSeconds = 0
        recordingLevel = 0
        voiceCloneSucceeded = true
        voiceCloneMessage = stoppedRunningSession
            ? "已自动暂停实时同传，正在启动麦克风…"
            : "正在启动麦克风…"

        Task { @MainActor [weak self] in
            guard let self else { return }
            if stoppedRunningSession {
                // Give CoreAudio a brief moment to release the microphone from the stopped session
                try? await Task.sleep(for: .milliseconds(160))
            }
            guard self.recordingSampleKind == kind else { return }
            do {
                let startResult = try await self.sampleRecorder.start(inputDeviceUID: uid, outputURL: url) { [weak self] level in
                    Task { @MainActor [weak self] in self?.recordingLevel = level }
                }
                guard self.recordingSampleKind == kind else {
                    self.sampleRecorder.stop()
                    return
                }
                self.voiceCloneSucceeded = true
                if startResult.fellBackToDefault {
                    self.voiceCloneMessage = "原选麦克风离线，已自动改用「\(startResult.usedDeviceName)」录制中，请开始说话…"
                } else if stoppedRunningSession {
                    self.voiceCloneMessage = "已暂停同传，正在用「\(startResult.usedDeviceName)」录制中，请开始说话…"
                } else {
                    self.voiceCloneMessage = "正在用「\(startResult.usedDeviceName)」录制中，请开始说话…"
                }

                let startedAt = ProcessInfo.processInfo.systemUptime
                self.recordingTimerTask?.cancel()
                self.recordingTimerTask = Task { @MainActor [weak self] in
                    var warnedNoAudio = false
                    while !Task.isCancelled {
                        try? await Task.sleep(for: .milliseconds(150))
                        guard let self, self.recordingSampleKind != nil else { return }
                        self.recordingSeconds = self.sampleRecorder.recordedSeconds

                        if !warnedNoAudio,
                           self.recordingSeconds == 0,
                           ProcessInfo.processInfo.systemUptime - startedAt > 2.5 {
                            warnedNoAudio = true
                            self.voiceCloneSucceeded = false
                            self.voiceCloneMessage = "麦克风暂未收到音频信号，请切换上方录音麦克风或检查系统麦克风权限。"
                            LiveSubLogger.log("VoiceSample", "no frames received after 2.5s (\(self.sampleRecorder.diagnosticSummary))")
                        }

                        // Auto-stop limits: reference 30 s, consent 15 s
                        let limit: Double = (self.recordingSampleKind == .reference) ? 30 : 15
                        if self.recordingSeconds >= limit {
                            self.stopSampleRecording()
                            return
                        }
                    }
                }
            } catch {
                self.recordingSampleKind = nil
                self.recordingLevel = 0
                self.voiceCloneMessage = error.localizedDescription
                self.voiceCloneSucceeded = false
                LiveSubLogger.log("VoiceSample", "startSampleRecording failed: \(error.localizedDescription)")
            }
        }
    }

    public func stopSampleRecording() {
        guard let kind = recordingSampleKind else { return }
        recordingTimerTask?.cancel()
        recordingTimerTask = nil
        let seconds = sampleRecorder.stop()
        recordingSampleKind = nil
        recordingLevel = 0
        refreshSampleDurations()

        let fileSize = (try? FileManager.default.attributesOfItem(atPath: sampleURL(kind).path)[.size] as? Int) ?? 0
        LiveSubLogger.log("VoiceSample", "completed kind=\(kind.rawValue) seconds=\(String(format: "%.2f", seconds)) bytes=\(fileSize)")

        if kind == .reference {
            if seconds < 10 || seconds > 30.5 {
                voiceCloneMessage = String(format: "参考音频时长 %.1f 秒，需要 10–30 秒，请重录。", seconds)
                voiceCloneSucceeded = false
            } else {
                voiceCloneMessage = String(format: "参考音频已录好（%.1f 秒），可点击播放试听或继续录第②步。", seconds)
                voiceCloneSucceeded = true
            }
        } else {
            if seconds < 3 {
                voiceCloneMessage = String(format: "授权声明仅 %.1f 秒，太短了，请完整清晰地念一遍。", seconds)
                voiceCloneSucceeded = false
            } else {
                voiceCloneMessage = String(format: "授权声明已录好（%.1f 秒）。两段都齐备后即可点击「③ 生成我的音色」。", seconds)
                voiceCloneSucceeded = true
            }
        }
    }

    public func playSample(_ kind: VoiceSampleKind) {
        samplePreviewSound?.stop()
        guard let sound = NSSound(contentsOf: sampleURL(kind), byReference: false) else { return }
        samplePreviewSound = sound
        sound.play()
    }

    public var canCreateMyVoice: Bool {
        referenceSampleSeconds >= 10 && referenceSampleSeconds <= 30.5 && consentSampleSeconds >= 3 && !voiceCloneBusy
    }

    public func createMyVoice(displayName: String) {
        guard canCreateMyVoice else { return }
        let key = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let source = try? Data(contentsOf: sampleURL(.reference)),
              let consent = try? Data(contentsOf: sampleURL(.consent)) else {
            voiceCloneMessage = "读取录音文件失败，请重录。"
            voiceCloneSucceeded = false
            return
        }
        let name = displayName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "我的音色" : displayName
        let langCode = consentLanguage.rawValue
        voiceCloneBusy = true
        voiceCloneMessage = "正在优化音量并上传核验（\(langCode)），通常需要 10–40 秒…"
        voiceCloneSucceeded = false
        Task { @MainActor [weak self] in
            do {
                let voice = try await GeminiVoiceService.createReplicatedVoice(
                    apiKey: key,
                    sourceWAV: source,
                    consentWAV: consent,
                    displayName: name,
                    languageCode: langCode
                )
                guard let self else { return }
                self.config.myVoiceID = voice.id
                self.config.myVoiceName = voice.displayName
                self.config.localTTSEngine = .geminiMyVoice
                self.voiceCloneBusy = false
                self.voiceCloneSucceeded = true
                self.voiceCloneMessage = "已生成「\(voice.displayName)」，并已切换为当前英文语音引擎。"
                LiveSubLogger.log("MyVoice", "created replicated voice id=\(voice.id)")
            } catch {
                guard let self else { return }
                self.voiceCloneBusy = false
                self.voiceCloneSucceeded = false
                self.voiceCloneMessage = error.localizedDescription
                LiveSubLogger.log("MyVoice", "create failed: \(error.localizedDescription)")
            }
        }
    }

    public func deleteMyVoice() {
        let id = config.myVoiceID
        guard !id.isEmpty else { return }
        let key = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        voiceCloneBusy = true
        Task { @MainActor [weak self] in
            do {
                try await GeminiVoiceService.deleteVoice(apiKey: key, voiceID: id)
                guard let self else { return }
                self.config.myVoiceID = ""
                self.config.myVoiceName = ""
                if self.config.localTTSEngine == .geminiMyVoice {
                    self.config.localTTSEngine = .geminiNative
                }
                self.voiceCloneBusy = false
                self.voiceCloneSucceeded = true
                self.voiceCloneMessage = "已从你的 Gemini 项目中删除该音色。"
            } catch {
                guard let self else { return }
                self.voiceCloneBusy = false
                self.voiceCloneSucceeded = false
                self.voiceCloneMessage = error.localizedDescription
            }
        }
    }

    public func refreshHardwareCatalogs() {
        headphonesDetected = LocalTTSCatalog.isLikelyHeadphones(outputUID: config.localTTSOutputDeviceUID)
        refreshSampleDurations()
        runningApps = SystemAudioProcessCatalog.runningApps()
        inputDevices = LocalTTSCatalog.inputDevices()
        outputDevices = LocalTTSCatalog.outputDevices()
        systemEnglishVoices = LocalTTSCatalog.systemEnglishVoices()
        kokoroInstallation = LocalTTSCatalog.detectKokoroInstallation()
    }

    public var currentLocalInputName: String {
        if config.localInputDeviceUID.isEmpty {
            if let def = inputDevices.first(where: \.isDefault) {
                return "默认（\(def.name)）"
            }
            return "系统默认输入"
        }
        return inputDevices.first(where: { $0.id == config.localInputDeviceUID })?.name ?? "已选设备（离线）"
    }

    public func refreshRunningApps() {
        refreshHardwareCatalogs()
    }

    public func testLocalTTS() -> String {
        localTTSEngine.speakTestSample(using: currentLocalTTSSettings(forceEnabled: true))
    }

    public func toggleSession() {
        if isSessionRunning {
            stopSession()
        } else {
            startSession()
        }
    }

    public func startSession() {
        if let missing = missingCredentialsMessage {
            lastBannerError = missing
            return
        }
        guard config.remoteEnabled || config.localEnabled else {
            lastBannerError = "请至少开启「对方声音」或「我的麦克风」中的一路音频。"
            return
        }

        lastBannerError = nil
        isSessionRunning = true
        elapsedSeconds = 0
        startElapsedTimer()

        remoteAudioPlayer.setEnabled(config.playTranslatedAudio, volume: config.translatedAudioVolume)
        localTTSEngine.apply(settings: currentLocalTTSSettings(forceEnabled: nil))

        if config.remoteEnabled {
            startRemoteTrack()
        }
        if config.localEnabled {
            Task { await startLocalTrack() }
        }
    }

    public func stopSession() {
        isSessionRunning = false
        timerTask?.cancel()
        timerTask = nil

        stopRemoteTrack()
        stopLocalTrack()
        remoteAudioPlayer.stop()
        localTTSEngine.stop()
        echoGate.reset()
        echoLoopGuard.reset()
        suppressCurrentLocalTurnTTS = false
        isLocalTTSSpeaking = false

        accumulator.finalizeAll()
        syncPublishedSegments()
    }

    /// Clears only the floating HUD screen without deleting the full meeting transcript history.
    public func clearHUDScreen() {
        accumulator.finalizeAll()
        syncPublishedSegments()
        hudVisibleStartIndex = allSegments.count
    }

    /// Restores previous meeting lines to the floating HUD.
    public func restoreHUDScreen() {
        hudVisibleStartIndex = 0
    }

    /// Clears all meeting transcript history and resets voiceprint clusters for a fresh meeting.
    public func clearTranscript() {
        accumulator.clear()
        hudVisibleStartIndex = 0
        resetSpeakerProfiles()
        syncPublishedSegments()
    }

    public func resetSpeakerProfiles() {
        remoteDiarizer.reset()
        seenRemoteSpeakerIDs.removeAll()
        customSpeakerNames.removeAll()
        detectedRemoteSpeakerCount = 0
        activeRemoteSpeakerID = SpeakerTrack.remote.rawValue
        activeRemoteSpeakerLabel = SpeakerTrack.remote.displayName
        activeRemoteColorIndex = 0
    }

    public func renameSpeaker(speakerID: String, to newName: String) {
        let trimmed = newName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        customSpeakerNames[speakerID] = trimmed
        if activeRemoteSpeakerID == speakerID {
            activeRemoteSpeakerLabel = trimmed
        }
        accumulator.renameSpeaker(speakerID: speakerID, newName: trimmed)
        syncPublishedSegments()
    }

    public func swapLanguages() {
        let oldRemote = config.remoteTargetLanguage
        config.remoteTargetLanguage = config.localTargetLanguage
        config.localTargetLanguage = oldRemote
    }

    public func exportMarkdown() -> String {
        TranscriptExporter.toMarkdown(segments: allSegments)
    }

    public func exportPlainText() -> String {
        TranscriptExporter.toPlainText(segments: allSegments)
    }

    public func exportSRT() -> String {
        TranscriptExporter.toSRT(segments: allSegments)
    }

    public func copyAllTranscript() {
        let md = exportMarkdown()
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(md, forType: .string)
    }

    // MARK: - Track Management

    private func currentLocalTTSSettings(forceEnabled: Bool?) -> LocalEnglishTTSEngine.Settings {
        LocalEnglishTTSEngine.Settings(
            enabled: forceEnabled ?? (isSessionRunning && config.localTTSEnabled && config.localEnabled),
            mode: config.localTTSEngine,
            outputDeviceUID: config.localTTSOutputDeviceUID,
            volume: config.localTTSVolume,
            speechRate: config.localTTSSpeechRate,
            systemVoiceID: config.localTTSVoiceID,
            kokoroVoiceID: config.localKokoroVoiceID,
            apiKey: apiKey.trimmingCharacters(in: .whitespacesAndNewlines),
            myVoiceID: config.myVoiceID,
            targetLanguageBCP47: config.localTargetLanguage.ttsBCP47Code
        )
    }

    private func startRemoteTrack() {
        stopRemoteTrack()

        let targetLang = config.remoteTargetLanguage
        let client = RealtimeTranslateProviderFactory.makeClient(
            provider: config.provider,
            track: .remote
        ) { [weak self] event in
            Task { @MainActor [weak self] in
                self?.handleEvent(event, for: .remote, targetLanguageCode: targetLang.rawValue)
            }
        }
        remoteClient = client

        client.connect(options: RealtimeSessionOptions(
            track: .remote,
            targetLanguage: targetLang,
            echoTargetLanguage: config.echoTargetLanguage,
            systemInstruction: buildSystemInstruction(for: .remote),
            glossaryPrompt: config.glossaryPrompt,
            wantAudioOutput: config.playTranslatedAudio,
            config: config,
            credentials: providerCredentials
        ))

        systemCapture.updateGate(
            enabled: config.silenceGateEnabled,
            thresholdDB: config.silenceThresholdDB
        )
        remoteDeviceCapture.updateGate(
            enabled: config.silenceGateEnabled,
            thresholdDB: config.silenceThresholdDB
        )
        remoteDiarizer.updateSensitivity(config.speakerSensitivity)

        let diarizer = self.remoteDiarizer

        if case .audioInputDevice(let uid, _) = config.captureTarget {
            Task { @MainActor [weak self, weak client] in
                guard let self, let client else { return }
                do {
                    try await self.remoteDeviceCapture.start(
                        inputDeviceUID: uid,
                        onChunk: { [weak self, weak client] chunk in
                            client?.sendAudioChunk(chunk)
                            if let assignment = diarizer.processAudioChunk(chunk) {
                                Task { @MainActor [weak self] in
                                    self?.applyRemoteSpeakerAssignment(assignment)
                                }
                            }
                        },
                        onLevel: { [weak self] level, speaking in
                            if !speaking {
                                diarizer.notifySilenceChunk()
                            }
                            Task { @MainActor [weak self] in
                                self?.remoteAudioLevel = level
                                self?.remoteSpeaking = speaking
                            }
                        }
                    )
                } catch {
                    self.remoteState = .error(error.localizedDescription)
                    self.lastBannerError = error.localizedDescription
                    client.disconnect()
                    if self.remoteClient === client {
                        self.remoteClient = nil
                    }
                }
            }
            return
        }

        do {
            try systemCapture.start(
                target: config.captureTarget,
                onChunk: { [weak self, weak client] chunk in
                    client?.sendAudioChunk(chunk)
                    if let assignment = diarizer.processAudioChunk(chunk) {
                        Task { @MainActor [weak self] in
                            self?.applyRemoteSpeakerAssignment(assignment)
                        }
                    }
                },
                onLevel: { [weak self] level, speaking in
                    if !speaking {
                        diarizer.notifySilenceChunk()
                    }
                    Task { @MainActor [weak self] in
                        self?.remoteAudioLevel = level
                        self?.remoteSpeaking = speaking
                    }
                }
            )
        } catch {
            remoteState = .error(error.localizedDescription)
            lastBannerError = error.localizedDescription
            client.disconnect()
            remoteClient = nil
        }
    }

    private func stopRemoteTrack() {
        systemCapture.stop()
        remoteDeviceCapture.stop()
        remoteClient?.disconnect()
        remoteClient = nil
        remoteState = .idle
        remoteAudioLevel = 0
        remoteSpeaking = false
        accumulator.finalizeTurn(speaker: .remote)
        syncPublishedSegments()
    }

    private func startLocalTrack() async {
        stopLocalTrack()

        let targetLang = config.localTargetLanguage
        let client = RealtimeTranslateProviderFactory.makeClient(
            provider: config.provider,
            track: .local
        ) { [weak self] event in
            Task { @MainActor [weak self] in
                self?.handleEvent(event, for: .local, targetLanguageCode: targetLang.rawValue)
            }
        }
        localClient = client

        client.connect(options: RealtimeSessionOptions(
            track: .local,
            targetLanguage: targetLang,
            echoTargetLanguage: config.echoTargetLanguage,
            systemInstruction: buildSystemInstruction(for: .local),
            glossaryPrompt: config.glossaryPrompt,
            wantAudioOutput: config.localTTSEnabled && config.localTTSEngine == .geminiNative,
            config: config,
            credentials: providerCredentials
        ))

        micCapture.updateGate(
            enabled: config.silenceGateEnabled,
            thresholdDB: config.silenceThresholdDB
        )

        let gate = self.echoGate
        let ttsEngine = self.localTTSEngine
        let selectedInputUID = config.localInputDeviceUID

        gate.reset()

        do {
            try await micCapture.start(
                inputDeviceUID: selectedInputUID,
                onChunk: { [weak client] chunk in
                    let db = AudioChunkGate.computeDecibels(pcm16Data: chunk)
                    let out = gate.process(
                        chunk: chunk,
                        chunkDB: db,
                        secondsSinceAudible: ttsEngine.secondsSinceAudibleOutput
                    )
                    if let hold = out.holdPlaybackSeconds {
                        ttsEngine.holdPlayback(for: hold)
                    }
                    if out.didBargeIn {
                        LiveSubLogger.log("EchoGate", "Barge-in: user speech over TTS (\(String(format: "%.1f", db)) dB) -> playback held")
                    }
                    for c in out.toSend {
                        client?.sendAudioChunk(c)
                    }
                },
                onLevel: { [weak self] level, speaking in
                    let suppressed = gate.isSuppressingEcho(secondsSinceAudible: ttsEngine.secondsSinceAudibleOutput)
                    Task { @MainActor [weak self] in
                        self?.localAudioLevel = suppressed ? 0 : level
                        self?.localSpeaking = suppressed ? false : speaking
                    }
                }
            )
        } catch {
            localState = .error(error.localizedDescription)
            lastBannerError = error.localizedDescription
            client.disconnect()
            localClient = nil
        }
    }

    private func stopLocalTrack() {
        micCapture.stop()
        localClient?.disconnect()
        localClient = nil
        localState = .idle
        localAudioLevel = 0
        localSpeaking = false
        accumulator.finalizeTurn(speaker: .local)
        syncPublishedSegments()
    }

    private func applyRemoteSpeakerAssignment(_ assignment: SpeakerAssignment) {
        guard config.enableRemoteDiarization else { return }

        seenRemoteSpeakerIDs.insert(assignment.speakerID)
        detectedRemoteSpeakerCount = seenRemoteSpeakerIDs.count

        let resolvedName = customSpeakerNames[assignment.speakerID] ?? assignment.defaultName
        activeRemoteSpeakerID = assignment.speakerID
        activeRemoteSpeakerLabel = resolvedName
        activeRemoteColorIndex = assignment.colorIndex

        accumulator.updateActiveSpeaker(
            track: .remote,
            speakerID: assignment.speakerID,
            speakerLabel: resolvedName,
            colorIndex: assignment.colorIndex,
            splitIfDifferent: assignment.didSwitchSpeaker
        )
        syncPublishedSegments()
    }

    private func handleEvent(
        _ event: GeminiLiveEvent,
        for track: SpeakerTrack,
        targetLanguageCode: String
    ) {
        let speakerID: String
        let speakerLabel: String
        let colorIndex: Int

        if track == .remote && config.enableRemoteDiarization {
            speakerID = activeRemoteSpeakerID
            speakerLabel = activeRemoteSpeakerLabel
            colorIndex = activeRemoteColorIndex
        } else {
            speakerID = track.rawValue
            speakerLabel = customSpeakerNames[track.rawValue] ?? track.displayName
            colorIndex = (track == .local) ? -1 : 0
        }

        switch event {
        case .stateChanged(let state):
            if track == .remote {
                remoteState = state
            } else {
                localState = state
            }
            if case .error(let msg) = state {
                lastBannerError = "\(track.displayName)通道：\(msg)"
            }

        case .inputTranscript(let text, let langCode, _):
            LiveSubLogger.log("Transcript-\(track.rawValue)", "IN[\(langCode ?? "?")]: \(text)")
            let ttsRecent = isLocalTTSRecentlyAudible
            if track == .local && config.localTTSEnabled && config.localTTSDuplexMode != .fullDuplexPure {
                if echoLoopGuard.recordAndDetectRepetitionLoop(text) {
                    triggerLocalLoopBreaker(reason: "input repetition: \(text)")
                    return
                }
                if echoLoopGuard.detectRepeatedUtteranceEcho(text, secondsSinceAudible: localTTSEngine.secondsSinceAudibleOutput) {
                    // Drop only this fragment; never suppress the rest of the user's turn
                    LiveSubLogger.log("EchoGuard", "Dropped re-heard fragment (speaker echo transcribed back): \(text)")
                    return
                }
                if echoLoopGuard.isLikelySelfEcho(
                    inputText: text,
                    detectedLanguageCode: langCode,
                    targetLanguageCode: targetLanguageCode,
                    echoTargetLanguage: config.echoTargetLanguage,
                    isTTSRecentlyActive: ttsRecent
                ) {
                    LiveSubLogger.log("EchoGuard", "Blocked local self-echo input: \(text) (lang=\(langCode ?? "?"))")
                    suppressCurrentLocalTurnTTS = true
                    localTTSEngine.flushPlayback()
                    return
                } else if EchoLoopGuard.containsCJK(text) {
                    suppressCurrentLocalTurnTTS = false
                }
            } else if track == .remote && config.localTTSEnabled && ttsRecent {
                if echoLoopGuard.isLikelySelfEcho(
                    inputText: text,
                    detectedLanguageCode: langCode,
                    targetLanguageCode: config.localTargetLanguage.rawValue,
                    echoTargetLanguage: false,
                    isTTSRecentlyActive: true
                ) {
                    LiveSubLogger.log("EchoGuard", "Blocked remote reflection of local TTS: \(text)")
                    return
                }
            }

            accumulator.appendInputTranscript(
                speaker: track,
                speakerID: speakerID,
                speakerLabel: speakerLabel,
                speakerColorIndex: colorIndex,
                text: text,
                languageCode: langCode,
                targetLanguageCode: targetLanguageCode
            )
            syncPublishedSegments()

        case .outputTranscript(let text, _):
            LiveSubLogger.log("Transcript-\(track.rawValue)", "OUT: \(text)")
            if track == .local {
                if echoLoopGuard.recordAndDetectRepetitionLoop(text) {
                    triggerLocalLoopBreaker(reason: "output repetition: \(text)")
                    return
                }
                if suppressCurrentLocalTurnTTS {
                    LiveSubLogger.log("EchoGuard", "Suppressed local echo output transcript: \(text)")
                    return
                }
            }
            accumulator.appendOutputTranscript(
                speaker: track,
                speakerID: speakerID,
                speakerLabel: speakerLabel,
                speakerColorIndex: colorIndex,
                text: text,
                targetLanguageCode: targetLanguageCode
            )
            if track == .local && config.localTTSEnabled {
                echoLoopGuard.recordSpokenTTS(text)
                localTTSEngine.handleTranslatedTextFragment(text)
            }
            syncPublishedSegments()

        case .translatedAudioPCM24k(let pcmData):
            if track == .remote && config.playTranslatedAudio {
                remoteAudioPlayer.enqueuePCM24kInt16(pcmData)
            } else if track == .local && config.localTTSEnabled && !suppressCurrentLocalTurnTTS {
                localTTSEngine.handleGeminiNativePCM24k(pcmData)
            }

        case .turnComplete:
            if track == .remote && config.playTranslatedAudio {
                remoteAudioPlayer.flushStreamTail()
            } else if track == .local {
                if config.localTTSEnabled && !suppressCurrentLocalTurnTTS {
                    localTTSEngine.finishTurn()
                }
                suppressCurrentLocalTurnTTS = false
            }
            accumulator.finalizeTurn(speaker: track)
            syncPublishedSegments()

        case .interrupted:
            if track == .remote {
                remoteAudioPlayer.flush()
            } else if track == .local {
                localTTSEngine.flushPlayback()
            }
        }
    }

    private func syncPublishedSegments() {
        allSegments = accumulator.allVisibleSegments
    }

    /// Cuts off runaway model repetition / acoustic feedback loops immediately:
    /// flushes TTS playback, clears poisoned session context by cleanly reconnecting the local track.
    private func triggerLocalLoopBreaker(reason: String) {
        let now = ProcessInfo.processInfo.systemUptime
        LiveSubLogger.log("LoopBreaker", "Triggered (\(reason)) -> flushing TTS & resetting local session")
        suppressCurrentLocalTurnTTS = true
        localTTSEngine.flushPlayback()
        echoLoopGuard.reset()
        accumulator.finalizeTurn(speaker: .local)
        syncPublishedSegments()

        // Avoid rapid reconnect storm (at most once per 4 seconds)
        guard isSessionRunning, config.localEnabled, (now - lastLoopResetUptime) > 4.0 else {
            return
        }
        lastLoopResetUptime = now
        Task { @MainActor [weak self] in
            guard let self, self.isSessionRunning, self.config.localEnabled else { return }
            await self.startLocalTrack()
            self.suppressCurrentLocalTurnTTS = false
        }
    }

    private func applyLiveConfigDelta(oldValue: LiveSubConfiguration, newValue: LiveSubConfiguration) {
        if oldValue.silenceGateEnabled != newValue.silenceGateEnabled ||
            oldValue.silenceThresholdDB != newValue.silenceThresholdDB {
            systemCapture.updateGate(
                enabled: newValue.silenceGateEnabled,
                thresholdDB: newValue.silenceThresholdDB
            )
            remoteDeviceCapture.updateGate(
                enabled: newValue.silenceGateEnabled,
                thresholdDB: newValue.silenceThresholdDB
            )
            micCapture.updateGate(
                enabled: newValue.silenceGateEnabled,
                thresholdDB: newValue.silenceThresholdDB
            )
        }

        if oldValue.speakerSensitivity != newValue.speakerSensitivity {
            remoteDiarizer.updateSensitivity(newValue.speakerSensitivity)
        }

        if oldValue.localTTSOutputDeviceUID != newValue.localTTSOutputDeviceUID {
            headphonesDetected = LocalTTSCatalog.isLikelyHeadphones(outputUID: newValue.localTTSOutputDeviceUID)
        }

        if oldValue.localTTSDuplexMode != newValue.localTTSDuplexMode {
            echoGate.setMode(Self.gateMode(for: newValue.localTTSDuplexMode))
        }

        if oldValue.enableRemoteDiarization != newValue.enableRemoteDiarization && !newValue.enableRemoteDiarization {
            activeRemoteSpeakerID = SpeakerTrack.remote.rawValue
            activeRemoteSpeakerLabel = SpeakerTrack.remote.displayName
            activeRemoteColorIndex = 0
        }

        if oldValue.playTranslatedAudio != newValue.playTranslatedAudio ||
            oldValue.translatedAudioVolume != newValue.translatedAudioVolume {
            if isSessionRunning {
                remoteAudioPlayer.setEnabled(
                    newValue.playTranslatedAudio,
                    volume: newValue.translatedAudioVolume
                )
            }
        }

        if oldValue.localTTSEnabled != newValue.localTTSEnabled ||
            oldValue.localTTSEngine != newValue.localTTSEngine ||
            oldValue.localTTSOutputDeviceUID != newValue.localTTSOutputDeviceUID ||
            oldValue.localTTSVolume != newValue.localTTSVolume ||
            oldValue.localTTSSpeechRate != newValue.localTTSSpeechRate ||
            oldValue.localTTSVoiceID != newValue.localTTSVoiceID ||
            oldValue.localKokoroVoiceID != newValue.localKokoroVoiceID ||
            oldValue.myVoiceID != newValue.myVoiceID ||
            oldValue.localTargetLanguage != newValue.localTargetLanguage ||
            oldValue.localEnabled != newValue.localEnabled {
            if isSessionRunning {
                localTTSEngine.apply(settings: currentLocalTTSSettings(forceEnabled: nil))
            }
        }

        guard isSessionRunning else { return }

        let providerChanged = oldValue.provider != newValue.provider ||
            oldValue.geminiModel != newValue.geminiModel ||
            oldValue.qwenModel != newValue.qwenModel ||
            oldValue.qwenRegion != newValue.qwenRegion ||
            oldValue.qwenWorkspaceID != newValue.qwenWorkspaceID ||
            oldValue.qwenCustomWSURL != newValue.qwenCustomWSURL ||
            oldValue.qwenVoiceCloneMode != newValue.qwenVoiceCloneMode ||
            oldValue.qwenVoice != newValue.qwenVoice ||
            oldValue.openaiModel != newValue.openaiModel ||
            oldValue.openaiWSURL != newValue.openaiWSURL ||
            oldValue.openaiVoice != newValue.openaiVoice ||
            oldValue.doubaoResourceID != newValue.doubaoResourceID ||
            oldValue.doubaoWSURL != newValue.doubaoWSURL ||
            oldValue.doubaoMode != newValue.doubaoMode ||
            oldValue.customWSURL != newValue.customWSURL ||
            oldValue.customModel != newValue.customModel ||
            oldValue.customVoice != newValue.customVoice ||
            oldValue.customExtraHeadersJSON != newValue.customExtraHeadersJSON

        let remoteAudioModalityChanged = (newValue.provider != .gemini) &&
            (oldValue.playTranslatedAudio != newValue.playTranslatedAudio)

        let oldWantLocalNativeAudio = oldValue.localTTSEnabled && oldValue.localTTSEngine == .geminiNative
        let newWantLocalNativeAudio = newValue.localTTSEnabled && newValue.localTTSEngine == .geminiNative
        let localAudioModalityChanged = (newValue.provider != .gemini) &&
            (oldWantLocalNativeAudio != newWantLocalNativeAudio)

        if oldValue.remoteEnabled != newValue.remoteEnabled {
            if newValue.remoteEnabled { startRemoteTrack() } else { stopRemoteTrack() }
        } else if newValue.remoteEnabled && (
            providerChanged ||
            remoteAudioModalityChanged ||
            oldValue.remoteTargetLanguage != newValue.remoteTargetLanguage ||
            oldValue.captureTarget != newValue.captureTarget ||
            oldValue.echoTargetLanguage != newValue.echoTargetLanguage ||
            oldValue.glossaryPrompt != newValue.glossaryPrompt
        ) {
            startRemoteTrack()
        }

        if oldValue.localEnabled != newValue.localEnabled {
            if newValue.localEnabled {
                Task { await startLocalTrack() }
            } else {
                stopLocalTrack()
            }
        } else if newValue.localEnabled && (
            providerChanged ||
            localAudioModalityChanged ||
            oldValue.localTargetLanguage != newValue.localTargetLanguage ||
            oldValue.localInputDeviceUID != newValue.localInputDeviceUID ||
            oldValue.echoTargetLanguage != newValue.echoTargetLanguage ||
            oldValue.glossaryPrompt != newValue.glossaryPrompt
        ) {
            Task { await startLocalTrack() }
        }
    }

    private func buildSystemInstruction(for track: SpeakerTrack) -> String {
        let custom = config.glossaryPrompt.trimmingCharacters(in: .whitespacesAndNewlines)
        let roleNote: String
        if track == .remote {
            roleNote = "You are translating the remote meeting participant's speech accurately and naturally."
        } else {
            let targetName = config.localTargetLanguage.displayName
            if !config.echoTargetLanguage {
                roleNote = "You are translating the local user's speech into clean, concise \(targetName) sentences (omit hesitation fillers like 'uh' or 'um'). CRITICAL: If the incoming audio is already spoken in \(targetName) (such as speaker playback or echo), remain completely silent and output nothing."
            } else {
                roleNote = "You are translating the local user's meeting speech into clean, concise \(targetName) sentences (omit hesitation fillers like 'uh' or 'um')."
            }
        }
        if custom.isEmpty {
            return roleNote
        }
        return "\(roleNote) Follow these domain terms and style notes: \(custom)"
    }

    private func startElapsedTimer() {
        timerTask?.cancel()
        timerTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(1))
                guard !Task.isCancelled, let self, self.isSessionRunning else { return }
                self.elapsedSeconds += 1
            }
        }
    }
}
