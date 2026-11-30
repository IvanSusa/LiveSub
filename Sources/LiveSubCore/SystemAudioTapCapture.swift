import AVFoundation
import CoreAudio
import Foundation

public enum SystemAudioCaptureError: LocalizedError, Sendable {
    case tapCreationFailed(OSStatus)
    case formatQueryFailed(OSStatus)
    case aggregateDeviceFailed(OSStatus)
    case ioProcFailed(OSStatus)
    case startFailed(OSStatus)
    case targetAppNotFound(String)

    public var errorDescription: String? {
        switch self {
        case .tapCreationFailed(let status):
            return "创建系统音频捕获通道失败 (OSStatus \(status))。请在「系统设置 → 隐私与安全性 → 录屏与系统录音」中允许 LiveSub 捕获系统音频。"
        case .formatQueryFailed(let status):
            return "读取系统音频流格式失败 (OSStatus \(status))。"
        case .aggregateDeviceFailed(let status):
            return "创建虚拟聚合监听设备失败 (OSStatus \(status))。"
        case .ioProcFailed(let status):
            return "挂载音频回调失败 (OSStatus \(status))。"
        case .startFailed(let status):
            return "启动系统音频捕获失败 (OSStatus \(status))。"
        case .targetAppNotFound(let name):
            return "未检测到「\(name)」的音频进程。请先打开该应用或切换为「全部系统音频」。"
        }
    }
}

/// Captures macOS system audio (all apps except LiveSub, or a specific meeting app)
/// natively via CoreAudio Process Taps — zero virtual audio drivers (BlackHole) required.
public final class SystemAudioTapCapture: @unchecked Sendable {
    public typealias ChunkHandler = @Sendable (Data) -> Void
    public typealias LevelHandler = @Sendable (Float, Bool) -> Void

    private let lock = NSLock()
    private let resampler = PCM16kMonoResampler()
    private let chunkGate: AudioChunkGate
    private let ioQueue = DispatchQueue(label: "com.ivan.LiveSub.systemAudioTap", qos: .userInteractive)

    private var tapID: AudioObjectID = kAudioObjectUnknown
    private var aggregateDeviceID: AudioObjectID = kAudioObjectUnknown
    private var ioProcID: AudioDeviceIOProcID?
    private var isRunning = false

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

    public func start(
        target: AudioCaptureTarget,
        onChunk: @escaping ChunkHandler,
        onLevel: @escaping LevelHandler
    ) throws {
        stop()

        lock.lock()
        self.onChunk = onChunk
        self.onLevel = onLevel
        lock.unlock()

        chunkGate.reset()

        let tapDescription = try makeTapDescription(for: target)
        var newTapID: AudioObjectID = kAudioObjectUnknown
        let tapStatus = AudioHardwareCreateProcessTap(tapDescription, &newTapID)
        guard tapStatus == noErr, newTapID != kAudioObjectUnknown else {
            throw SystemAudioCaptureError.tapCreationFailed(tapStatus)
        }

        var streamDesc = AudioStreamBasicDescription()
        var formatSize = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        var formatAddress = AudioObjectPropertyAddress(
            mSelector: kAudioTapPropertyFormat,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        let formatStatus = AudioObjectGetPropertyData(
            newTapID,
            &formatAddress,
            0,
            nil,
            &formatSize,
            &streamDesc
        )
        guard formatStatus == noErr,
              let tapFormat = AVAudioFormat(streamDescription: &streamDesc) else {
            AudioHardwareDestroyProcessTap(newTapID)
            throw SystemAudioCaptureError.formatQueryFailed(formatStatus)
        }

        let aggregateUID = "com.ivan.LiveSub.aggregate.\(UUID().uuidString)"
        var aggregateDict: [String: Any] = [
            kAudioAggregateDeviceNameKey: "LiveSub System Tap",
            kAudioAggregateDeviceUIDKey: aggregateUID,
            kAudioAggregateDeviceIsPrivateKey: true,
            kAudioAggregateDeviceIsStackedKey: false,
            kAudioAggregateDeviceTapAutoStartKey: true,
            kAudioAggregateDeviceTapListKey: [
                [
                    kAudioSubTapDriftCompensationKey: true,
                    kAudioSubTapUIDKey: tapDescription.uuid.uuidString
                ]
            ]
        ]

        if let outputUID = SystemAudioProcessCatalog.defaultOutputDeviceUID() {
            aggregateDict[kAudioAggregateDeviceMainSubDeviceKey] = outputUID
            aggregateDict[kAudioAggregateDeviceSubDeviceListKey] = [
                [kAudioSubDeviceUIDKey: outputUID]
            ]
        }

        var newAggregateID: AudioObjectID = kAudioObjectUnknown
        let aggStatus = AudioHardwareCreateAggregateDevice(
            aggregateDict as CFDictionary,
            &newAggregateID
        )
        guard aggStatus == noErr, newAggregateID != kAudioObjectUnknown else {
            AudioHardwareDestroyProcessTap(newTapID)
            throw SystemAudioCaptureError.aggregateDeviceFailed(aggStatus)
        }

        var newProcID: AudioDeviceIOProcID?
        let procStatus = AudioDeviceCreateIOProcIDWithBlock(
            &newProcID,
            newAggregateID,
            ioQueue
        ) { [weak self] _, inInputData, _, _, _ in
            self?.handleIOBuffer(inInputData, tapFormat: tapFormat)
        }
        guard procStatus == noErr, let validProcID = newProcID else {
            AudioHardwareDestroyAggregateDevice(newAggregateID)
            AudioHardwareDestroyProcessTap(newTapID)
            throw SystemAudioCaptureError.ioProcFailed(procStatus)
        }

        let startStatus = AudioDeviceStart(newAggregateID, validProcID)
        guard startStatus == noErr else {
            AudioDeviceDestroyIOProcID(newAggregateID, validProcID)
            AudioHardwareDestroyAggregateDevice(newAggregateID)
            AudioHardwareDestroyProcessTap(newTapID)
            throw SystemAudioCaptureError.startFailed(startStatus)
        }

        lock.lock()
        self.tapID = newTapID
        self.aggregateDeviceID = newAggregateID
        self.ioProcID = validProcID
        self.isRunning = true
        lock.unlock()
    }

    public func stop() {
        lock.lock()
        let curAgg = aggregateDeviceID
        let curProc = ioProcID
        let curTap = tapID
        let wasRunning = isRunning
        aggregateDeviceID = kAudioObjectUnknown
        ioProcID = nil
        tapID = kAudioObjectUnknown
        isRunning = false
        onChunk = nil
        onLevel = nil
        lock.unlock()

        if wasRunning, curAgg != kAudioObjectUnknown, let proc = curProc {
            AudioDeviceStop(curAgg, proc)
        }
        if curAgg != kAudioObjectUnknown, let proc = curProc {
            AudioDeviceDestroyIOProcID(curAgg, proc)
        }
        if curAgg != kAudioObjectUnknown {
            AudioHardwareDestroyAggregateDevice(curAgg)
        }
        if curTap != kAudioObjectUnknown {
            AudioHardwareDestroyProcessTap(curTap)
        }
        chunkGate.reset()
    }

    private func makeTapDescription(for target: AudioCaptureTarget) throws -> CATapDescription {
        let description: CATapDescription
        switch target {
        case .allSystemAudio:
            let excluded: [AudioObjectID]
            if let selfID = SystemAudioProcessCatalog.currentProcessAudioObjectID() {
                excluded = [selfID]
            } else {
                excluded = []
            }
            description = CATapDescription(monoGlobalTapButExcludeProcesses: excluded)
            // On macOS 26+, also exclude by bundleID so LiveSub's own TTS audio is excluded
            // even if LiveSub hasn't created a CoreAudio output process object yet at tap start!
            if #available(macOS 26.0, *),
               let selfBundleID = Bundle.main.bundleIdentifier,
               !selfBundleID.isEmpty {
                description.bundleIDs = [selfBundleID]
                description.isExclusive = true
                description.isProcessRestoreEnabled = true
            }

        case .specificApp(let bundleID, let name):
            let processIDs = SystemAudioProcessCatalog.findAudioObjectIDs(forBundleID: bundleID)
            if !processIDs.isEmpty {
                description = CATapDescription(monoMixdownOfProcesses: processIDs)
            } else if #available(macOS 26.0, *) {
                let bundleTap = CATapDescription()
                bundleTap.bundleIDs = [bundleID]
                bundleTap.isExclusive = false
                bundleTap.isMono = true
                bundleTap.isMixdown = true
                bundleTap.isProcessRestoreEnabled = true
                description = bundleTap
            } else {
                throw SystemAudioCaptureError.targetAppNotFound(name)
            }

        case .audioInputDevice(_, let name):
            throw SystemAudioCaptureError.targetAppNotFound(name)
        }

        description.name = "LiveSub System Tap"
        description.isPrivate = true
        description.muteBehavior = .unmuted
        return description
    }

    private func handleIOBuffer(
        _ inputBufferListPtr: UnsafePointer<AudioBufferList>,
        tapFormat: AVAudioFormat
    ) {
        let bufferList = UnsafeMutableAudioBufferListPointer(
            UnsafeMutablePointer(mutating: inputBufferListPtr)
        )
        guard !bufferList.isEmpty else { return }

        // If the aggregate device also has sub-device inputs (e.g. combo USB interface),
        // CoreAudio appends the tap's buffer(s) at the end of the input buffer list.
        let expectedBuffers = tapFormat.isInterleaved ? 1 : Int(tapFormat.channelCount)
        let startIndex = max(0, bufferList.count - expectedBuffers)
        let tapSlice = bufferList[startIndex..<bufferList.count]
        guard let firstBuffer = tapSlice.first,
              firstBuffer.mData != nil,
              firstBuffer.mDataByteSize > 0 else {
            return
        }

        let bytesPerFrame = max(1, Int(tapFormat.streamDescription.pointee.mBytesPerFrame))
        let frameCount = AVAudioFrameCount(Int(firstBuffer.mDataByteSize) / bytesPerFrame)
        guard frameCount > 0,
              let pcmBuffer = AVAudioPCMBuffer(pcmFormat: tapFormat, frameCapacity: frameCount) else {
            return
        }
        pcmBuffer.frameLength = frameCount

        let dstList = UnsafeMutableAudioBufferListPointer(pcmBuffer.mutableAudioBufferList)
        for (offset, srcBuf) in tapSlice.enumerated() where offset < dstList.count {
            guard let srcData = srcBuf.mData, let dstData = dstList[offset].mData else { continue }
            let copySize = min(Int(srcBuf.mDataByteSize), Int(dstList[offset].mDataByteSize))
            memcpy(dstData, srcData, copySize)
            dstList[offset].mDataByteSize = UInt32(copySize)
        }

        guard let pcm16 = resampler.convert(buffer: pcmBuffer) else { return }
        let gated = chunkGate.push(pcm16kMono: pcm16)

        lock.lock()
        let chunkCallback = onChunk
        let levelCallback = onLevel
        lock.unlock()

        levelCallback?(gated.normalizedLevel, gated.isSpeaking)
        for chunk in gated.chunksToSend {
            chunkCallback?(chunk)
        }
    }
}
