import AVFoundation
import Foundation

/// Converts arbitrary PCM audio buffers into Gemini Live API's native format:
/// 16 kHz, 16-bit signed little-endian, mono linear PCM.
public final class PCM16kMonoResampler: @unchecked Sendable {
    public static let targetSampleRate: Double = 16_000
    public static let targetFormat: AVAudioFormat = {
        AVAudioFormat(
            commonFormat: .pcmFormatInt16,
            sampleRate: targetSampleRate,
            channels: 1,
            interleaved: true
        )!
    }()

    private let lock = NSLock()
    private var sourceFormat: AVAudioFormat?
    private var converter: AVAudioConverter?

    public init() {}

    public func convert(buffer: AVAudioPCMBuffer) -> Data? {
        lock.lock()
        defer { lock.unlock() }

        let inputFormat = buffer.format
        if sourceFormat == nil || !formatsEqual(sourceFormat!, inputFormat) {
            sourceFormat = inputFormat
            let newConverter = AVAudioConverter(from: inputFormat, to: Self.targetFormat)
            newConverter?.downmix = true
            converter = newConverter
        }
        guard let converter else { return nil }

        let ratio = Self.targetSampleRate / max(1.0, inputFormat.sampleRate)
        let chunkCapacity = AVAudioFrameCount(max(512, Int(ceil(Double(buffer.frameLength) * ratio)) + 512))
        guard let outputBuffer = AVAudioPCMBuffer(
            pcmFormat: Self.targetFormat,
            frameCapacity: chunkCapacity
        ) else {
            return nil
        }

        final class Box: @unchecked Sendable {
            var consumed = false
            let input: AVAudioPCMBuffer
            init(_ input: AVAudioPCMBuffer) { self.input = input }
        }

        let box = Box(buffer)
        var collected = Data()
        var conversionError: NSError?

        while true {
            outputBuffer.frameLength = 0
            let status = converter.convert(to: outputBuffer, error: &conversionError) { _, outStatus in
                if box.consumed {
                    outStatus.pointee = .noDataNow
                    return nil
                }
                box.consumed = true
                outStatus.pointee = .haveData
                return box.input
            }

            if status == .error || conversionError != nil {
                break
            }

            if outputBuffer.frameLength > 0, let int16Data = outputBuffer.int16ChannelData {
                let byteCount = Int(outputBuffer.frameLength) * MemoryLayout<Int16>.size
                collected.append(UnsafeBufferPointer(start: int16Data[0], count: Int(outputBuffer.frameLength)))
                _ = byteCount
            }

            if status == .inputRanDry || status == .endOfStream || outputBuffer.frameLength == 0 {
                break
            }
        }

        return collected.isEmpty ? nil : collected
    }

    private func formatsEqual(_ lhs: AVAudioFormat, _ rhs: AVAudioFormat) -> Bool {
        lhs.sampleRate == rhs.sampleRate &&
        lhs.channelCount == rhs.channelCount &&
        lhs.commonFormat == rhs.commonFormat &&
        lhs.isInterleaved == rhs.isInterleaved
    }
}

/// Buffers 16 kHz Int16 mono PCM into exact 100 ms chunks (3,200 bytes),
/// computes RMS audio levels for UI metering, and applies an optional smart
/// silence gate with 200 ms pre-roll + 1.8 s hangover so speech onset is never clipped
/// and Gemini cleanly finalizes utterances without wasting tokens on dead silence.
public final class AudioChunkGate: @unchecked Sendable {
    public struct Output: Sendable {
        public let chunksToSend: [Data]
        public let normalizedLevel: Float
        public let decibels: Double
        public let isSpeaking: Bool
    }

    /// 16,000 Hz * 0.1 s * 2 bytes = 3,200 bytes
    public static let defaultChunkBytes = 3_200

    private let lock = NSLock()
    private let chunkBytes: Int
    private let preRollCount: Int
    private let hangoverChunks: Int

    private var silenceGateEnabled: Bool
    private var silenceThresholdDB: Double

    private var pendingBytes = Data()
    private var preRollRing: [Data] = []
    private var hangoverRemaining = 0

    public init(
        chunkBytes: Int = AudioChunkGate.defaultChunkBytes,
        preRollCount: Int = 2,
        hangoverChunks: Int = 18,
        silenceGateEnabled: Bool = true,
        silenceThresholdDB: Double = -48.0
    ) {
        self.chunkBytes = max(320, chunkBytes)
        self.preRollCount = max(0, preRollCount)
        self.hangoverChunks = max(1, hangoverChunks)
        self.silenceGateEnabled = silenceGateEnabled
        self.silenceThresholdDB = silenceThresholdDB
    }

    public func updateSettings(silenceGateEnabled: Bool, silenceThresholdDB: Double) {
        lock.lock()
        self.silenceGateEnabled = silenceGateEnabled
        self.silenceThresholdDB = silenceThresholdDB
        lock.unlock()
    }

    public func reset() {
        lock.lock()
        pendingBytes.removeAll(keepingCapacity: true)
        preRollRing.removeAll(keepingCapacity: true)
        hangoverRemaining = 0
        lock.unlock()
    }

    public func push(pcm16kMono data: Data) -> Output {
        lock.lock()
        defer { lock.unlock() }

        pendingBytes.append(data)

        var emitted: [Data] = []
        var latestDB: Double = -80.0
        var latestLevel: Float = 0.0
        var speakingNow = hangoverRemaining > 0

        while pendingBytes.count >= chunkBytes {
            let chunk = Data(pendingBytes.prefix(chunkBytes))
            pendingBytes.removeFirst(chunkBytes)

            let db = Self.computeDecibels(pcm16Data: chunk)
            latestDB = db
            latestLevel = Self.normalize(decibels: db)

            if !silenceGateEnabled {
                emitted.append(chunk)
                speakingNow = db >= silenceThresholdDB
                continue
            }

            if db >= silenceThresholdDB {
                if hangoverRemaining == 0 && !preRollRing.isEmpty {
                    emitted.append(contentsOf: preRollRing)
                    preRollRing.removeAll(keepingCapacity: true)
                }
                emitted.append(chunk)
                hangoverRemaining = hangoverChunks
                speakingNow = true
            } else if hangoverRemaining > 0 {
                emitted.append(chunk)
                hangoverRemaining -= 1
                speakingNow = hangoverRemaining > 0
            } else {
                if preRollCount > 0 {
                    preRollRing.append(chunk)
                    if preRollRing.count > preRollCount {
                        preRollRing.removeFirst(preRollRing.count - preRollCount)
                    }
                }
                speakingNow = false
            }
        }

        return Output(
            chunksToSend: emitted,
            normalizedLevel: latestLevel,
            decibels: latestDB,
            isSpeaking: speakingNow
        )
    }

    public static func computeDecibels(pcm16Data: Data) -> Double {
        let sampleCount = pcm16Data.count / MemoryLayout<Int16>.size
        guard sampleCount > 0 else { return -80.0 }

        var sumSquares: Double = 0
        pcm16Data.withUnsafeBytes { rawBuffer in
            let samples = rawBuffer.bindMemory(to: Int16.self)
            for i in 0..<sampleCount {
                let normalized = Double(samples[i]) / Double(Int16.max)
                sumSquares += normalized * normalized
            }
        }
        let rms = sqrt(sumSquares / Double(sampleCount))
        guard rms > 1e-6 else { return -80.0 }
        return max(-80.0, min(0.0, 20.0 * log10(rms)))
    }

    public static func normalize(decibels: Double) -> Float {
        // Maps [-65 dB, -8 dB] to [0.0, 1.0] for responsive UI VU meters.
        let clamped = max(-65.0, min(-8.0, decibels))
        return Float((clamped + 65.0) / 57.0)
    }
}
