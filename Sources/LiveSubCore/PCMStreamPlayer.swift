import AudioToolbox
import AVFoundation
import CoreAudio
import Foundation

/// Continuous Float32 circular ring buffer for glitch-free real-time CoreAudio rendering.
public final class AudioSampleRingBuffer: @unchecked Sendable {
    private let lock = NSLock()
    private var storage: [Float]
    private let capacity: Int
    private var readIndex: Int = 0
    private var writeIndex: Int = 0
    private var count: Int = 0

    private let prebufferSamples: Int
    private var isPrimed: Bool = false
    private var forceFlush: Bool = false
    private var fadeInRemaining: Int = 0
    private var lastOutputSample: Float = 0
    private var pausedUntilUptime: TimeInterval = 0
    private var resumeFadePending = false
    private var lastAudibleUptime: TimeInterval = 0

    /// Seconds since the speaker last emitted audible sound (peak > ~-42 dBFS). `.infinity` if never.
    public var secondsSinceAudibleOutput: TimeInterval {
        lock.withLock {
            lastAudibleUptime == 0 ? .infinity : ProcessInfo.processInfo.systemUptime - lastAudibleUptime
        }
    }

    /// Pauses rendering (outputs silence, keeps queued audio) until `seconds` from now.
    /// Used to defer TTS while the user is talking so the mic never hears our own playback.
    public func holdPlayback(for seconds: TimeInterval) {
        lock.withLock {
            let until = ProcessInfo.processInfo.systemUptime + seconds
            if until > pausedUntilUptime {
                pausedUntilUptime = until
            }
        }
    }

    public init(capacitySamples: Int = 24_000 * 60, prebufferSamples: Int = 24_000 * 180 / 1000) {
        self.capacity = max(4_800, capacitySamples)
        self.storage = [Float](repeating: 0, count: self.capacity)
        self.prebufferSamples = max(480, min(self.capacity / 4, prebufferSamples))
    }

    public var availableSamples: Int {
        lock.withLock { count }
    }

    public var isPlayingOrBuffered: Bool {
        lock.withLock { count > 0 || isPrimed }
    }

    public func write(samples: [Float]) {
        guard !samples.isEmpty else { return }
        lock.withLock {
            for s in samples {
                if count == capacity {
                    // Drop oldest sample on extreme overflow to keep real-time latency bounded
                    readIndex = (readIndex + 1) % capacity
                    count -= 1
                }
                storage[writeIndex] = s
                writeIndex = (writeIndex + 1) % capacity
                count += 1
            }
            if !isPrimed && count >= prebufferSamples {
                isPrimed = true
                fadeInRemaining = 96 // 4 ms smooth fade-in at 24 kHz
            }
        }
    }

    public func writeInt16PCM(_ data: Data) {
        let sampleCount = data.count / MemoryLayout<Int16>.size
        guard sampleCount > 0 else { return }
        var floats = [Float](repeating: 0, count: sampleCount)
        data.withUnsafeBytes { raw in
            let ptr = raw.bindMemory(to: Int16.self)
            let inv: Float = 1.0 / Float(Int16.max)
            for i in 0..<sampleCount {
                floats[i] = Float(ptr[i]) * inv
            }
        }
        write(samples: floats)
    }

    /// Forces any short buffered tail (< prebufferSamples) to begin draining immediately.
    public func flushTail() {
        lock.withLock {
            if count > 0 {
                forceFlush = true
                if !isPrimed {
                    isPrimed = true
                    fadeInRemaining = 96
                }
            }
        }
    }

    public func clear() {
        lock.withLock {
            readIndex = 0
            writeIndex = 0
            count = 0
            isPrimed = false
            forceFlush = false
            fadeInRemaining = 0
            lastOutputSample = 0
        }
    }

    /// Pulls `frameCount` continuous samples onto the real-time CoreAudio render buffer.
    /// Returns `(renderedAudibleAudio, becameCompletelyEmpty)`.
    public func read(
        into destination: UnsafeMutablePointer<Float>,
        frameCount: Int,
        volume: Float
    ) -> (hasAudio: Bool, drainedNow: Bool) {
        lock.withLock {
            let now = ProcessInfo.processInfo.systemUptime
            if now < pausedUntilUptime {
                // Held while the user is talking: fade to silence, keep queued audio for later
                var tail = lastOutputSample
                for i in 0..<frameCount {
                    tail *= 0.85
                    destination[i] = tail
                }
                lastOutputSample = 0
                resumeFadePending = true
                return (false, false)
            }

            guard isPrimed || forceFlush else {
                memset(destination, 0, frameCount * MemoryLayout<Float>.size)
                return (false, false)
            }

            if resumeFadePending && count > 0 {
                fadeInRemaining = 96
                resumeFadePending = false
            }

            if count == 0 {
                // Smooth exponential decay of last sample to 0 to guarantee zero click on underrun
                var tail = lastOutputSample
                for i in 0..<frameCount {
                    tail *= 0.85
                    destination[i] = tail
                }
                lastOutputSample = 0
                let wasPlaying = isPrimed || forceFlush
                isPrimed = false
                forceFlush = false
                return (false, wasPlaying)
            }

            let toCopy = min(frameCount, count)
            var peak: Float = 0
            for i in 0..<toCopy {
                var sample = storage[readIndex] * volume
                readIndex = (readIndex + 1) % capacity
                if fadeInRemaining > 0 {
                    let progress = Float(96 - fadeInRemaining) / 96.0
                    let gain = 0.5 * (1.0 - cos(Float.pi * progress))
                    sample *= gain
                    fadeInRemaining -= 1
                }
                destination[i] = sample
                lastOutputSample = sample
                let mag = abs(sample)
                if mag > peak { peak = mag }
            }
            count -= toCopy
            if peak > 0.008 {
                lastAudibleUptime = now
            }

            if toCopy < frameCount {
                // Smoothly decay remaining samples of this render quantum to zero
                var tail = lastOutputSample
                for i in toCopy..<frameCount {
                    tail *= 0.88
                    destination[i] = tail
                }
                lastOutputSample = 0
                isPrimed = false
                forceFlush = false
                return (true, true)
            }

            return (true, false)
        }
    }
}

/// Studio-smooth continuous 24 kHz audio player backed by `AVAudioSourceNode` + `AudioSampleRingBuffer`.
/// Eliminates all `AVAudioPlayerNode.scheduleBuffer` gaps, mid-sentence re-priming stutters, and completion races.
public final class PCM24kStreamPlayer: @unchecked Sendable {
    public typealias PlaybackActivityHandler = @Sendable (Bool) -> Void

    private let lock = NSLock()
    private let renderFormat: AVAudioFormat
    private let ringBuffer: AudioSampleRingBuffer
    private let statusQueue = DispatchQueue(label: "com.ivan.LiveSub.playerStatus")

    private var engine: AVAudioEngine?
    private var sourceNode: AVAudioSourceNode?
    private var timePitch: AVAudioUnitTimePitch?
    private var currentCatchUpRate: Float = 1.0
    private var catchUpRecheckScheduled = false
    private var configObserver: NSObjectProtocol?
    private var enabled = false
    private var volume: Float = 0.80
    private var outputDeviceUID: String = ""

    private var isReportingActive = false
    private var lastAudioEnqueuedUptime: TimeInterval = 0
    private var autoFlushWorkItem: DispatchWorkItem?
    private var idleDebounceWorkItem: DispatchWorkItem?
    private var onActivityChanged: PlaybackActivityHandler?

    public init(
        prebufferMs: Int = 180,
        coalesceMs: Int = 0, // Kept for signature compatibility
        onActivityChanged: PlaybackActivityHandler? = nil
    ) {
        _ = coalesceMs
        self.renderFormat = AVAudioFormat(
            commonFormat: .pcmFormatFloat32,
            sampleRate: 24_000,
            channels: 1,
            interleaved: false
        )!
        let prebufferSamples = max(480, (24_000 * prebufferMs) / 1000)
        self.ringBuffer = AudioSampleRingBuffer(
            capacitySamples: 24_000 * 60,
            prebufferSamples: prebufferSamples
        )
        self.onActivityChanged = onActivityChanged
    }

    deinit {
        stop()
    }

    public func setActivityHandler(_ handler: PlaybackActivityHandler?) {
        lock.withLock {
            self.onActivityChanged = handler
        }
    }

    public func setEnabled(_ isEnabled: Bool, volume: Double, outputDeviceUID: String = "") {
        let needsRestart: Bool = lock.withLock {
            self.volume = Float(max(0.0, min(1.0, volume)))
            let deviceChanged = (self.outputDeviceUID != outputDeviceUID)
            let stateChanged = (self.enabled != isEnabled)
            self.outputDeviceUID = outputDeviceUID
            self.enabled = isEnabled
            return stateChanged || (isEnabled && deviceChanged)
        }

        if needsRestart {
            stop()
            if isEnabled {
                startIfNeeded()
            }
        }
    }

    public var secondsSinceAudibleOutput: TimeInterval {
        ringBuffer.secondsSinceAudibleOutput
    }

    public func holdPlayback(for seconds: TimeInterval) {
        ringBuffer.holdPlayback(for: seconds)
    }

    public var isActivelyPlaying: Bool {
        lock.withLock {
            guard enabled, let eng = engine, eng.isRunning else { return false }
            return isReportingActive || ringBuffer.isPlayingOrBuffered
        }
    }

    /// Pushes streaming 24 kHz Int16 mono PCM bytes directly into the continuous ring buffer.
    /// Only triggers "actively speaking" when the chunk actually contains audible speech (> -44 dB),
    /// ignoring Gemini's continuous silent padding frames.
    public func enqueuePCM24kInt16(_ data: Data) {
        guard !data.isEmpty else { return }
        let isEnabled = lock.withLock { enabled }
        guard isEnabled else { return }

        let chunkDB = AudioChunkGate.computeDecibels(pcm16Data: data)
        let isAudible = chunkDB > -44.0

        ensureEngineRunning()
        ringBuffer.writeInt16PCM(data)
        adjustCatchUpRate()

        if isAudible {
            lock.withLock {
                lastAudioEnqueuedUptime = ProcessInfo.processInfo.systemUptime
            }
            notifyActiveIfNeeded()
        } else {
            // Silent padding frames mean speech has paused; if no audible speech for > 0.6s, mark idle cleanly
            let silentDuration = lock.withLock {
                ProcessInfo.processInfo.systemUptime - lastAudioEnqueuedUptime
            }
            if silentDuration > 0.60 {
                scheduleIdleCheckAfterDrain()
            }
        }
        scheduleShortPhraseFlushFallback()
    }

    /// Signals end of an utterance so any short audio (< 180 ms) plays immediately without waiting.
    public func flushStreamTail() {
        cancelAutoFlush()
        ringBuffer.flushTail()
    }

    /// Decodes a complete audio file (CAF / WAV / AIFF) into 24 kHz Float32 and pushes seamlessly into the ring buffer.
    public func enqueueAudioFile(at url: URL) {
        guard lock.withLock({ enabled }) else { return }
        guard let file = try? AVAudioFile(forReading: url) else { return }
        let frameCount = AVAudioFrameCount(file.length)
        guard frameCount > 0,
              let inputBuffer = AVAudioPCMBuffer(pcmFormat: file.processingFormat, frameCapacity: frameCount) else {
            return
        }
        do {
            try file.read(into: inputBuffer)
            enqueueContiguousBuffer(inputBuffer)
        } catch {
            return
        }
    }

    public func enqueueWAVFile(at url: URL) {
        enqueueAudioFile(at: url)
    }

    public func enqueueContiguousBuffer(_ inputBuffer: AVAudioPCMBuffer) {
        guard lock.withLock({ enabled }), inputBuffer.frameLength > 0 else { return }
        ensureEngineRunning()

        if inputBuffer.format.sampleRate == renderFormat.sampleRate &&
            inputBuffer.format.channelCount == renderFormat.channelCount &&
            inputBuffer.format.commonFormat == renderFormat.commonFormat &&
            inputBuffer.format.isInterleaved == renderFormat.isInterleaved,
           let ch = inputBuffer.floatChannelData?[0] {
            let arr = Array(UnsafeBufferPointer(start: ch, count: Int(inputBuffer.frameLength)))
            ringBuffer.write(samples: arr)
            adjustCatchUpRate()
            ringBuffer.flushTail()
            notifyActiveIfNeeded()
            return
        }

        guard let converter = AVAudioConverter(from: inputBuffer.format, to: renderFormat) else { return }
        converter.downmix = true

        let ratio = renderFormat.sampleRate / max(1.0, inputBuffer.format.sampleRate)
        let cap = AVAudioFrameCount(max(1024, Int(ceil(Double(inputBuffer.frameLength) * ratio)) + 1024))
        guard let converted = AVAudioPCMBuffer(pcmFormat: renderFormat, frameCapacity: cap) else { return }

        final class Box: @unchecked Sendable {
            var used = false
            let buf: AVAudioPCMBuffer
            init(_ b: AVAudioPCMBuffer) { self.buf = b }
        }
        let box = Box(inputBuffer)
        var err: NSError?
        _ = converter.convert(to: converted, error: &err) { _, status in
            if box.used {
                status.pointee = .noDataNow
                return nil
            }
            box.used = true
            status.pointee = .haveData
            return box.buf
        }

        if err == nil, converted.frameLength > 0, let ch = converted.floatChannelData?[0] {
            let arr = Array(UnsafeBufferPointer(start: ch, count: Int(converted.frameLength)))
            ringBuffer.write(samples: arr)
            adjustCatchUpRate()
            ringBuffer.flushTail()
            notifyActiveIfNeeded()
        }
    }

    public func flush() {
        cancelAutoFlush()
        ringBuffer.clear()
        reportIdleImmediately()
    }

    public func stop() {
        cancelAutoFlush()
        ringBuffer.clear()

        let (currentEngine, observer) = lock.withLock { () -> (AVAudioEngine?, NSObjectProtocol?) in
            let e = engine
            let o = configObserver
            engine = nil
            sourceNode = nil
            timePitch = nil
            currentCatchUpRate = 1.0
            configObserver = nil
            return (e, o)
        }

        if let observer {
            NotificationCenter.default.removeObserver(observer)
        }
        currentEngine?.stop()
        reportIdleImmediately()
    }

    // MARK: - Internal Engine & Activity Tracking

    private func scheduleShortPhraseFlushFallback() {
        // ONLY triggers when buffer is still waiting for initial prebuffer (< 180ms) for a tiny phrase;
        // NEVER interrupts or resets an actively playing stream!
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            let elapsed = self.lock.withLock {
                ProcessInfo.processInfo.systemUptime - self.lastAudioEnqueuedUptime
            }
            if elapsed >= 0.22 {
                self.ringBuffer.flushTail()
            }
        }
        lock.withLock {
            autoFlushWorkItem?.cancel()
            autoFlushWorkItem = work
        }
        statusQueue.asyncAfter(deadline: .now() + 0.24, execute: work)
    }

    private func cancelAutoFlush() {
        lock.withLock {
            autoFlushWorkItem?.cancel()
            autoFlushWorkItem = nil
        }
    }

    private func notifyActiveIfNeeded() {
        let handler: PlaybackActivityHandler? = lock.withLock {
            idleDebounceWorkItem?.cancel()
            idleDebounceWorkItem = nil
            if !isReportingActive {
                isReportingActive = true
                return onActivityChanged
            }
            return nil
        }
        handler?(true)
    }

    private func scheduleIdleCheckAfterDrain() {
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            let silentFor = self.lock.withLock {
                ProcessInfo.processInfo.systemUptime - self.lastAudioEnqueuedUptime
            }
            guard !self.ringBuffer.isPlayingOrBuffered || silentFor >= 0.70 else { return }
            let handler: PlaybackActivityHandler? = self.lock.withLock {
                guard self.isReportingActive else { return nil }
                self.isReportingActive = false
                return self.onActivityChanged
            }
            handler?(false)
        }
        lock.withLock {
            idleDebounceWorkItem?.cancel()
            idleDebounceWorkItem = work
        }
        statusQueue.asyncAfter(deadline: .now() + 0.35, execute: work)
    }

    private func reportIdleImmediately() {
        let handler: PlaybackActivityHandler? = lock.withLock {
            idleDebounceWorkItem?.cancel()
            idleDebounceWorkItem = nil
            if isReportingActive {
                isReportingActive = false
                return onActivityChanged
            }
            return nil
        }
        handler?(false)
    }

    private func ensureEngineRunning() {
        let (eng, isEnabled) = lock.withLock { (engine, enabled) }
        guard isEnabled else { return }
        if let eng, eng.isRunning { return }
        if let eng {
            do {
                try eng.start()
                return
            } catch {
                stopEngineOnly()
            }
        }
        startIfNeeded()
    }

    /// Seconds of translated audio queued but not yet played.
    public var queuedSeconds: Double {
        Double(ringBuffer.availableSamples) / 24_000.0
    }

    /// Speeds playback up slightly (pitch preserved) when audio backs up during continuous speech,
    /// so the interpretation never drifts many seconds behind the speaker.
    private func adjustCatchUpRate() {
        let backlog = queuedSeconds
        let target: Float
        if backlog > 6.0 {
            target = 1.35
        } else if backlog > 3.5 {
            target = 1.2
        } else if backlog > 2.0 {
            target = 1.1
        } else {
            target = 1.0
        }
        let (pitch, changed, needRecheck): (AVAudioUnitTimePitch?, Bool, Bool) = lock.withLock {
            let changed = abs(currentCatchUpRate - target) > 0.001
            if changed { currentCatchUpRate = target }
            let recheck = target > 1.0 && !catchUpRecheckScheduled
            if recheck { catchUpRecheckScheduled = true }
            return (timePitch, changed, recheck)
        }
        if changed {
            pitch?.rate = target
            LiveSubLogger.log("PCMPlayer", "catch-up rate=\(target) backlog=\(String(format: "%.1f", backlog))s")
        }
        if needRecheck {
            statusQueue.asyncAfter(deadline: .now() + 0.5) { [weak self] in
                guard let self else { return }
                self.lock.withLock { self.catchUpRecheckScheduled = false }
                self.adjustCatchUpRate()
            }
        }
    }

    private func stopEngineOnly() {
        let (e, o) = lock.withLock { () -> (AVAudioEngine?, NSObjectProtocol?) in
            let curE = engine
            let curO = configObserver
            engine = nil
            sourceNode = nil
            timePitch = nil
            currentCatchUpRate = 1.0
            configObserver = nil
            return (curE, curO)
        }
        if let o { NotificationCenter.default.removeObserver(o) }
        e?.stop()
    }

    private func startIfNeeded() {
        let (alreadyRunning, isEnabled, deviceUID) = lock.withLock {
            (engine != nil && engine?.isRunning == true, enabled, outputDeviceUID)
        }
        guard isEnabled, !alreadyRunning else { return }

        let audioEngine = AVAudioEngine()
        if !deviceUID.isEmpty,
           var targetDeviceID = LocalTTSCatalog.deviceID(forUID: deviceUID),
           let audioUnit = audioEngine.outputNode.audioUnit {
            AudioUnitSetProperty(
                audioUnit,
                kAudioOutputUnitProperty_CurrentDevice,
                kAudioUnitScope_Global,
                0,
                &targetDeviceID,
                UInt32(MemoryLayout<AudioDeviceID>.size)
            )
        }

        let ring = self.ringBuffer
        let node = AVAudioSourceNode(format: renderFormat) { [weak self] _, _, frameCount, audioBufferList -> OSStatus in
            let abl = UnsafeMutableAudioBufferListPointer(audioBufferList)
            guard let ptr = abl.first?.mData?.assumingMemoryBound(to: Float.self) else {
                return noErr
            }
            let vol = self?.lock.withLock { self?.volume ?? 0.8 } ?? 0.8
            let result = ring.read(into: ptr, frameCount: Int(frameCount), volume: vol)
            if result.drainedNow {
                self?.scheduleIdleCheckAfterDrain()
            }
            return noErr
        }

        audioEngine.attach(node)
        // Variable-rate (pitch-preserving) stage so backlog during continuous interpretation is caught up smoothly
        let pitch = AVAudioUnitTimePitch()
        pitch.rate = 1.0
        audioEngine.attach(pitch)
        audioEngine.connect(node, to: pitch, format: renderFormat)
        audioEngine.connect(pitch, to: audioEngine.mainMixerNode, format: renderFormat)

        let observer = NotificationCenter.default.addObserver(
            forName: .AVAudioEngineConfigurationChange,
            object: audioEngine,
            queue: nil
        ) { [weak self] _ in
            LiveSubLogger.log("PCMPlayer", "AVAudioEngineConfigurationChange -> rebuilding output engine")
            self?.stopEngineOnly()
        }

        audioEngine.prepare()
        do {
            try audioEngine.start()
            let accepted: Bool = lock.withLock {
                if enabled {
                    self.engine = audioEngine
                    self.sourceNode = node
                    self.timePitch = pitch
                    self.currentCatchUpRate = 1.0
                    self.configObserver = observer
                    return true
                }
                return false
            }
            if !accepted {
                NotificationCenter.default.removeObserver(observer)
                audioEngine.stop()
            }
        } catch {
            NotificationCenter.default.removeObserver(observer)
            audioEngine.stop()
            LiveSubLogger.log("PCMPlayer", "start failed: \(error.localizedDescription)")
        }
    }
}
