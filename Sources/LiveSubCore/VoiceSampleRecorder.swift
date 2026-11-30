import AudioToolbox
import AVFoundation
import CoreAudio
import Foundation

public enum VoiceSampleRecorderError: LocalizedError, Sendable {
    case permissionDenied
    case deviceNotFound
    case engineFailed(String)

    public var errorDescription: String? {
        switch self {
        case .permissionDenied: return "未获得麦克风权限，请在「系统设置 → 隐私与安全性 → 麦克风」中允许 LiveSub。"
        case .deviceNotFound: return "未找到可用的麦克风输入设备，请检查麦克风连接。"
        case .engineFailed(let msg): return "录音启动失败：\(msg)"
        }
    }
}

public struct VoiceSampleStartResult: Sendable, Equatable {
    public let usedDeviceName: String
    public let fellBackToDefault: Bool
    public let hardwareSampleRate: Double

    public init(usedDeviceName: String, fellBackToDefault: Bool, hardwareSampleRate: Double) {
        self.usedDeviceName = usedDeviceName
        self.fellBackToDefault = fellBackToDefault
        self.hardwareSampleRate = hardwareSampleRate
    }
}

/// Records a clean 24 kHz / mono / 16-bit WAV from any input device (used for voice replication samples).
/// Resilient to offline saved devices (falls back to system default mic) and Bluetooth/Continuity sample-rate changes.
public final class VoiceSampleRecorder: @unchecked Sendable {
    public typealias LevelHandler = @Sendable (Float) -> Void

    public static let targetFormat = AVAudioFormat(
        commonFormat: .pcmFormatInt16,
        sampleRate: 24_000,
        channels: 1,
        interleaved: true
    )!

    public static var wavSettings: [String: Any] {
        [
            AVFormatIDKey: kAudioFormatLinearPCM,
            AVSampleRateKey: 24_000,
            AVNumberOfChannelsKey: 1,
            AVLinearPCMBitDepthKey: 16,
            AVLinearPCMIsFloatKey: false,
            AVLinearPCMIsBigEndianKey: false
        ]
    }

    private let lock = NSLock()
    private var engine: AVAudioEngine?
    private var file: AVAudioFile?
    private var converter: AVAudioConverter?
    private var converterInputFormat: AVAudioFormat?
    private var framesWritten: AVAudioFramePosition = 0
    private var callbackCount: Int = 0
    private var lastWriteError: String?

    public init() {}

    public var recordedSeconds: Double {
        lock.withLock { Double(framesWritten) / 24_000.0 }
    }

    public var isRecording: Bool {
        lock.withLock { engine != nil }
    }

    public var diagnosticSummary: String {
        lock.withLock {
            let secs = String(format: "%.2f", Double(framesWritten) / 24_000.0)
            let errPart = lastWriteError.map { " err=\($0)" } ?? ""
            return "callbacks=\(callbackCount) frames=\(framesWritten) (\(secs)s)\(errPart)"
        }
    }

    @discardableResult
    public func start(
        inputDeviceUID: String,
        outputURL: URL,
        onLevel: @escaping LevelHandler
    ) async throws -> VoiceSampleStartResult {
        guard await MicrophoneCapture.requestPermission() else {
            LiveSubLogger.log("VoiceSample", "permission denied")
            throw VoiceSampleRecorderError.permissionDenied
        }
        stop()

        do {
            try FileManager.default.createDirectory(
                at: outputURL.deletingLastPathComponent(),
                withIntermediateDirectories: true
            )
            if FileManager.default.fileExists(atPath: outputURL.path) {
                try FileManager.default.removeItem(at: outputURL)
            }
        } catch {
            LiveSubLogger.log("VoiceSample", "directory/file prep failed: \(error.localizedDescription)")
            throw VoiceSampleRecorderError.engineFailed("无法创建录音目录：\(error.localizedDescription)")
        }

        let allInputs = LocalTTSCatalog.inputDevices()
        let defaultName = allInputs.first(where: \.isDefault)?.name ?? "系统默认麦克风"

        // Try requested device first; if offline or bind fails, automatically fall back to system default input.
        var usedName = defaultName
        var fellBack = false

        let audioEngine: AVAudioEngine
        let tapFormat: AVAudioFormat
        if !inputDeviceUID.isEmpty,
           let matched = allInputs.first(where: { $0.id == inputDeviceUID }),
           let devID = LocalTTSCatalog.inputDeviceID(forUID: inputDeviceUID),
           let bound = try? Self.buildEngine(deviceID: devID) {
            audioEngine = bound.engine
            tapFormat = bound.format
            usedName = matched.name
            fellBack = false
        } else {
            fellBack = !inputDeviceUID.isEmpty
            do {
                let def = try Self.buildEngine(deviceID: nil)
                audioEngine = def.engine
                tapFormat = def.format
                usedName = defaultName
            } catch {
                LiveSubLogger.log("VoiceSample", "default mic setup failed: \(error.localizedDescription)")
                throw error
            }
        }

        let outFile: AVAudioFile
        do {
            outFile = try AVAudioFile(
                forWriting: outputURL,
                settings: Self.wavSettings,
                commonFormat: .pcmFormatInt16,
                interleaved: true
            )
        } catch {
            LiveSubLogger.log("VoiceSample", "AVAudioFile open failed: \(error.localizedDescription)")
            throw VoiceSampleRecorderError.engineFailed(error.localizedDescription)
        }

        let initialConverter = AVAudioConverter(from: tapFormat, to: Self.targetFormat)
        initialConverter?.downmix = true

        lock.withLock {
            self.file = outFile
            self.converter = initialConverter
            self.converterInputFormat = initialConverter != nil ? tapFormat : nil
            self.framesWritten = 0
            self.callbackCount = 0
            self.lastWriteError = nil
        }

        // Use format: nil so AVAudioEngine delivers native buffers even if Bluetooth/Continuity renegotiates rate.
        audioEngine.inputNode.installTap(onBus: 0, bufferSize: 2048, format: nil) { [weak self] buffer, _ in
            guard let self, buffer.frameLength > 0 else { return }
            self.handleTapBuffer(buffer, onLevel: onLevel)
        }

        audioEngine.prepare()
        do {
            try audioEngine.start()
            lock.withLock { self.engine = audioEngine }
            LiveSubLogger.log(
                "VoiceSample",
                "started device='\(usedName)' fellBack=\(fellBack) hwRate=\(Int(tapFormat.sampleRate)) ch=\(tapFormat.channelCount) path=\(outputURL.lastPathComponent)"
            )
            return VoiceSampleStartResult(
                usedDeviceName: usedName,
                fellBackToDefault: fellBack,
                hardwareSampleRate: tapFormat.sampleRate
            )
        } catch {
            audioEngine.inputNode.removeTap(onBus: 0)
            lock.withLock {
                self.file = nil
                self.converter = nil
                self.converterInputFormat = nil
            }
            LiveSubLogger.log("VoiceSample", "engine.start failed: \(error.localizedDescription)")
            throw VoiceSampleRecorderError.engineFailed(error.localizedDescription)
        }
    }

    /// Stops recording and returns the recorded duration in seconds.
    @discardableResult
    public func stop() -> Double {
        let (eng, seconds, summary) = lock.withLock { () -> (AVAudioEngine?, Double, String) in
            let e = engine
            let secs = Double(framesWritten) / 24_000.0
            let diag = "callbacks=\(callbackCount) frames=\(framesWritten) (\(String(format: "%.2f", secs))s)"
            engine = nil
            file = nil // closes & flushes WAV header
            converter = nil
            converterInputFormat = nil
            return (e, secs, diag)
        }
        if let eng {
            eng.inputNode.removeTap(onBus: 0)
            eng.stop()
            LiveSubLogger.log("VoiceSample", "stopped \(summary)")
        }
        return seconds
    }

    /// Converts and appends an arbitrary PCM buffer into an open 24 kHz mono Int16 WAV `AVAudioFile`.
    /// Exposed internally for deterministic unit testing without needing a live microphone.
    static func convertAndWrite(
        buffer: AVAudioPCMBuffer,
        converter: AVAudioConverter,
        to file: AVAudioFile
    ) throws -> (framesWritten: AVAudioFrameCount, normalizedLevel: Float) {
        let ratio = 24_000.0 / max(1.0, buffer.format.sampleRate)
        let cap = AVAudioFrameCount(max(512.0, Double(buffer.frameLength) * ratio + 512.0))
        guard let out = AVAudioPCMBuffer(pcmFormat: targetFormat, frameCapacity: cap) else {
            return (0, 0)
        }

        final class InputBox: @unchecked Sendable { var supplied = false }
        let box = InputBox()
        var totalFrames: AVAudioFrameCount = 0
        var peakLevel: Float = 0

        for _ in 0..<8 {
            out.frameLength = 0
            var err: NSError?
            let status = converter.convert(to: out, error: &err) { _, outStatus in
                if box.supplied {
                    outStatus.pointee = .noDataNow
                    return nil
                }
                box.supplied = true
                outStatus.pointee = .haveData
                return buffer
            }
            if let err { throw err }
            if out.frameLength > 0 {
                try file.write(from: out)
                totalFrames += out.frameLength
                if let ptr = out.int16ChannelData?[0] {
                    let data = Data(bytes: ptr, count: Int(out.frameLength) * 2)
                    let lvl = AudioChunkGate.normalize(decibels: AudioChunkGate.computeDecibels(pcm16Data: data))
                    peakLevel = max(peakLevel, lvl)
                }
            }
            if status == .inputRanDry || status == .endOfStream || out.frameLength == 0 {
                break
            }
        }
        return (totalFrames, peakLevel)
    }

    // MARK: - Private

    private func handleTapBuffer(_ buffer: AVAudioPCMBuffer, onLevel: @escaping LevelHandler) {
        let (conv, outFile): (AVAudioConverter?, AVAudioFile?) = lock.withLock {
            callbackCount += 1
            guard let f = self.file else { return (nil, nil) }
            if self.converter == nil || self.converterInputFormat != buffer.format {
                if let fresh = AVAudioConverter(from: buffer.format, to: Self.targetFormat) {
                    fresh.downmix = true
                    self.converter = fresh
                    self.converterInputFormat = buffer.format
                }
            }
            return (self.converter, f)
        }
        guard let conv, let outFile else { return }

        do {
            let result = try Self.convertAndWrite(buffer: buffer, converter: conv, to: outFile)
            if result.framesWritten > 0 {
                lock.withLock { self.framesWritten += AVAudioFramePosition(result.framesWritten) }
                onLevel(result.normalizedLevel)
            }
        } catch {
            lock.withLock { self.lastWriteError = error.localizedDescription }
            LiveSubLogger.log("VoiceSample", "tap convert/write error: \(error.localizedDescription)")
        }
    }

    private static func buildEngine(deviceID: AudioDeviceID?) throws -> (engine: AVAudioEngine, format: AVAudioFormat) {
        let audioEngine = AVAudioEngine()
        let input = audioEngine.inputNode

        if var devID = deviceID {
            guard let unit = input.audioUnit else {
                throw VoiceSampleRecorderError.deviceNotFound
            }
            let status = AudioUnitSetProperty(
                unit,
                kAudioOutputUnitProperty_CurrentDevice,
                kAudioUnitScope_Global,
                0,
                &devID,
                UInt32(MemoryLayout<AudioDeviceID>.size)
            )
            guard status == noErr else {
                throw VoiceSampleRecorderError.deviceNotFound
            }
        }

        let hw = input.inputFormat(forBus: 0)
        let fmt = (hw.sampleRate > 0 && hw.channelCount > 0) ? hw : input.outputFormat(forBus: 0)
        guard fmt.sampleRate > 0, fmt.channelCount > 0 else {
            throw VoiceSampleRecorderError.engineFailed("无法读取麦克风采样格式")
        }
        return (audioEngine, fmt)
    }
}
