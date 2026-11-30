import AudioToolbox
import AVFoundation
import CoreAudio
import Foundation

public enum MicrophoneCaptureError: LocalizedError, Sendable {
    case permissionDenied
    case inputDeviceNotFound(String)
    case inputDeviceBindFailed(OSStatus)
    case invalidInputFormat
    case engineStartFailed(String)

    public var errorDescription: String? {
        switch self {
        case .permissionDenied:
            return "未获得麦克风权限。请在「系统设置 → 隐私与安全性 → 麦克风」中允许 LiveSub 访问麦克风。"
        case .inputDeviceNotFound(let uid):
            return "未找到所选音频输入设备（\(uid)），可能已断开连接。请重新选择输入设备。"
        case .inputDeviceBindFailed(let status):
            return "切换指定音频输入设备失败 (OSStatus \(status))。"
        case .invalidInputFormat:
            return "无法读取所选音频输入设备的采样格式。"
        case .engineStartFailed(let reason):
            return "启动音频输入采集失败：\(reason)"
        }
    }
}

/// Self-healing macOS CoreAudio/AVAudioEngine input capture.
/// Supports selecting any physical or virtual input device (USB mic, AirPods, Continuity iPhone Mic, BlackHole)
/// and automatically recovers from AVAudioEngineConfigurationChange events (e.g. when TTS output starts or
/// Continuity Camera renegotiates sample rate) so capture never silently dies after the first turn.
public final class MicrophoneCapture: @unchecked Sendable {
    public typealias ChunkHandler = @Sendable (Data) -> Void
    public typealias LevelHandler = @Sendable (Float, Bool) -> Void

    private let lock = NSLock()
    private let resampler = PCM16kMonoResampler()
    private let chunkGate: AudioChunkGate
    private let recoveryQueue = DispatchQueue(label: "com.ivan.LiveSub.micRecovery", qos: .userInitiated)

    private var engine: AVAudioEngine?
    private var configObserver: NSObjectProtocol?
    private var watchdogTask: Task<Void, Never>?
    private var isRunning = false
    private var isRecovering = false
    private var selectedDeviceUID: String = ""
    private var lastBufferUptime: TimeInterval = 0
    private var onChunk: ChunkHandler?
    private var onLevel: LevelHandler?

    public init(silenceGateEnabled: Bool = true, silenceThresholdDB: Double = -48.0) {
        self.chunkGate = AudioChunkGate(
            silenceGateEnabled: silenceGateEnabled,
            silenceThresholdDB: silenceThresholdDB
        )
    }

    deinit {
        stop()
    }

    public func updateGate(enabled: Bool, thresholdDB: Double) {
        chunkGate.updateSettings(silenceGateEnabled: enabled, silenceThresholdDB: thresholdDB)
    }

    public static func requestPermission() async -> Bool {
        switch AVCaptureDevice.authorizationStatus(for: .audio) {
        case .authorized:
            return true
        case .notDetermined:
            return await withCheckedContinuation { continuation in
                AVCaptureDevice.requestAccess(for: .audio) { granted in
                    continuation.resume(returning: granted)
                }
            }
        case .denied, .restricted:
            return false
        @unknown default:
            return false
        }
    }

    public func start(
        inputDeviceUID: String = "",
        onChunk: @escaping ChunkHandler,
        onLevel: @escaping LevelHandler
    ) async throws {
        let granted = await Self.requestPermission()
        guard granted else {
            throw MicrophoneCaptureError.permissionDenied
        }

        stop()

        lock.withLock {
            self.selectedDeviceUID = inputDeviceUID
            self.onChunk = onChunk
            self.onLevel = onLevel
            self.isRunning = true
            self.isRecovering = false
            self.lastBufferUptime = ProcessInfo.processInfo.systemUptime
        }

        do {
            try startEngineSync(inputDeviceUID: inputDeviceUID)
            startWatchdog()
        } catch {
            stop()
            throw error
        }
    }

    public func stop() {
        let (currentEngine, observer, wTask) = lock.withLock { () -> (AVAudioEngine?, NSObjectProtocol?, Task<Void, Never>?) in
            let e = engine
            let o = configObserver
            let w = watchdogTask
            engine = nil
            configObserver = nil
            watchdogTask = nil
            isRunning = false
            isRecovering = false
            onChunk = nil
            onLevel = nil
            return (e, o, w)
        }

        wTask?.cancel()
        if let observer {
            NotificationCenter.default.removeObserver(observer)
        }
        if let currentEngine {
            currentEngine.inputNode.removeTap(onBus: 0)
            currentEngine.stop()
        }
        chunkGate.reset()
    }

    // MARK: - Engine Setup & Auto-Recovery

    private func startEngineSync(inputDeviceUID: String) throws {
        let audioEngine = AVAudioEngine()
        let inputNode = audioEngine.inputNode

        if !inputDeviceUID.isEmpty {
            guard var targetDeviceID = LocalTTSCatalog.inputDeviceID(forUID: inputDeviceUID) else {
                throw MicrophoneCaptureError.inputDeviceNotFound(inputDeviceUID)
            }
            guard let audioUnit = inputNode.audioUnit else {
                throw MicrophoneCaptureError.inputDeviceBindFailed(-1)
            }
            let bindStatus = AudioUnitSetProperty(
                audioUnit,
                kAudioOutputUnitProperty_CurrentDevice,
                kAudioUnitScope_Global,
                0,
                &targetDeviceID,
                UInt32(MemoryLayout<AudioDeviceID>.size)
            )
            guard bindStatus == noErr else {
                throw MicrophoneCaptureError.inputDeviceBindFailed(bindStatus)
            }
        }

        let hwFormat = inputNode.inputFormat(forBus: 0)
        let tapFormat = (hwFormat.sampleRate > 0 && hwFormat.channelCount > 0)
            ? hwFormat
            : inputNode.outputFormat(forBus: 0)
        guard tapFormat.sampleRate > 0, tapFormat.channelCount > 0 else {
            throw MicrophoneCaptureError.invalidInputFormat
        }

        chunkGate.reset()

        inputNode.installTap(onBus: 0, bufferSize: 2048, format: tapFormat) { [weak self] buffer, _ in
            guard let self else { return }
            self.lock.withLock {
                self.lastBufferUptime = ProcessInfo.processInfo.systemUptime
            }
            guard let pcm16 = self.resampler.convert(buffer: buffer) else { return }
            let gated = self.chunkGate.push(pcm16kMono: pcm16)

            let (chunkCallback, levelCallback) = self.lock.withLock {
                (self.onChunk, self.onLevel)
            }

            levelCallback?(gated.normalizedLevel, gated.isSpeaking)
            for chunk in gated.chunksToSend {
                chunkCallback?(chunk)
            }
        }

        let observer = NotificationCenter.default.addObserver(
            forName: .AVAudioEngineConfigurationChange,
            object: audioEngine,
            queue: nil
        ) { [weak self] _ in
            self?.scheduleEngineRecovery()
        }

        audioEngine.prepare()
        do {
            try audioEngine.start()
            lock.withLock {
                self.engine = audioEngine
                self.configObserver = observer
                self.lastBufferUptime = ProcessInfo.processInfo.systemUptime
            }
        } catch {
            NotificationCenter.default.removeObserver(observer)
            inputNode.removeTap(onBus: 0)
            throw MicrophoneCaptureError.engineStartFailed(error.localizedDescription)
        }
    }

    private func startWatchdog() {
        let task = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(2))
                guard !Task.isCancelled, let self else { return }
                let needsRestart: Bool = self.lock.withLock {
                    guard self.isRunning, !self.isRecovering else { return false }
                    if let eng = self.engine, !eng.isRunning {
                        return true
                    }
                    // If Continuity iPhone Mic stalled without firing a notification for > 4s
                    let elapsed = ProcessInfo.processInfo.systemUptime - self.lastBufferUptime
                    return elapsed > 4.0
                }
                if needsRestart {
                    self.scheduleEngineRecovery()
                }
            }
        }
        lock.withLock {
            watchdogTask?.cancel()
            watchdogTask = task
        }
    }

    private func scheduleEngineRecovery() {
        let shouldProceed: Bool = lock.withLock {
            guard isRunning, !isRecovering else { return false }
            isRecovering = true
            return true
        }
        guard shouldProceed else { return }

        recoveryQueue.asyncAfter(deadline: .now() + 0.25) { [weak self] in
            guard let self else { return }
            let (stillRunning, deviceUID, oldEngine, oldObserver) = self.lock.withLock {
                () -> (Bool, String, AVAudioEngine?, NSObjectProtocol?) in
                guard self.isRunning else {
                    self.isRecovering = false
                    return (false, "", nil, nil)
                }
                let e = self.engine
                let o = self.configObserver
                self.engine = nil
                self.configObserver = nil
                return (true, self.selectedDeviceUID, e, o)
            }
            guard stillRunning else { return }

            if let oldObserver {
                NotificationCenter.default.removeObserver(oldObserver)
            }
            if let oldEngine {
                oldEngine.inputNode.removeTap(onBus: 0)
                oldEngine.stop()
            }

            do {
                try self.startEngineSync(inputDeviceUID: deviceUID)
            } catch {
                // Retry once more with default input if the selected Continuity/USB device transiently vanished
                _ = try? self.startEngineSync(inputDeviceUID: "")
            }

            self.lock.withLock {
                self.isRecovering = false
            }
        }
    }
}
