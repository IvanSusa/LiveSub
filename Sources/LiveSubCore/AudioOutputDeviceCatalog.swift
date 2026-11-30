import AVFoundation
import CoreAudio
import Foundation

public struct AudioOutputDevice: Identifiable, Hashable, Sendable {
    public let id: String          // Device UID
    public let deviceID: AudioDeviceID
    public let name: String
    public let isDefault: Bool
    public let isVirtual: Bool

    public init(id: String, deviceID: AudioDeviceID, name: String, isDefault: Bool, isVirtual: Bool) {
        self.id = id
        self.deviceID = deviceID
        self.name = name
        self.isDefault = isDefault
        self.isVirtual = isVirtual
    }
}

public struct AudioInputDevice: Identifiable, Hashable, Sendable {
    public let id: String          // Device UID
    public let deviceID: AudioDeviceID
    public let name: String
    public let channelCount: Int
    public let isDefault: Bool
    public let isVirtual: Bool

    public init(
        id: String,
        deviceID: AudioDeviceID,
        name: String,
        channelCount: Int,
        isDefault: Bool,
        isVirtual: Bool
    ) {
        self.id = id
        self.deviceID = deviceID
        self.name = name
        self.channelCount = channelCount
        self.isDefault = isDefault
        self.isVirtual = isVirtual
    }
}

public struct LocalVoiceOption: Identifiable, Hashable, Sendable {
    public let id: String
    public let voiceName: String
    public let displayName: String
    public let language: String

    public init(id: String, voiceName: String? = nil, displayName: String, language: String) {
        self.id = id
        self.voiceName = voiceName ?? id
        self.displayName = displayName
        self.language = language
    }
}

public struct KokoroInstallation: Sendable, Equatable {
    public let rootDirectory: URL
    public let cliPath: URL
    public let modelPath: URL
    public let configPath: URL
    public let voicesDirectory: URL
    public let availableVoices: [LocalVoiceOption]

    public init(
        rootDirectory: URL,
        cliPath: URL,
        modelPath: URL,
        configPath: URL,
        voicesDirectory: URL,
        availableVoices: [LocalVoiceOption]
    ) {
        self.rootDirectory = rootDirectory
        self.cliPath = cliPath
        self.modelPath = modelPath
        self.configPath = configPath
        self.voicesDirectory = voicesDirectory
        self.availableVoices = availableVoices
    }
}

/// Discovers macOS CoreAudio output devices, built-in Apple TTS voices, and any installed local Kokoro TTS bundle.
public enum LocalTTSCatalog {
    public static func outputDevices() -> [AudioOutputDevice] {
        let defaultUID = SystemAudioProcessCatalog.defaultOutputDeviceUID()

        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDevices,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(
            AudioObjectID(kAudioObjectSystemObject),
            &address,
            0,
            nil,
            &size
        ) == noErr, size > 0 else {
            return []
        }

        let count = Int(size) / MemoryLayout<AudioDeviceID>.size
        var deviceIDs = [AudioDeviceID](repeating: kAudioObjectUnknown, count: count)
        guard AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject),
            &address,
            0,
            nil,
            &size,
            &deviceIDs
        ) == noErr else {
            return []
        }

        let virtualKeywords = ["blackhole", "loopback", "soundflower", "vb-cable", "steam", "virtual", "aggregate"]
        var devices: [AudioOutputDevice] = []

        for devID in deviceIDs where devID != kAudioObjectUnknown {
            guard hasOutputChannels(devID),
                  let uid = readStringProperty(devID, selector: kAudioDevicePropertyDeviceUID),
                  let name = readStringProperty(devID, selector: kAudioObjectPropertyName) else {
                continue
            }
            if uid.hasPrefix("com.ivan.LiveSub.aggregate.") { continue }
            let lower = name.lowercased()
            let isVirtual = virtualKeywords.contains { lower.contains($0) }
            devices.append(AudioOutputDevice(
                id: uid,
                deviceID: devID,
                name: name,
                isDefault: uid == defaultUID,
                isVirtual: isVirtual
            ))
        }

        return devices.sorted { lhs, rhs in
            if lhs.isDefault != rhs.isDefault { return lhs.isDefault }
            return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedAscending
        }
    }

    public static func deviceID(forUID uid: String) -> AudioDeviceID? {
        guard !uid.isEmpty else { return nil }
        return outputDevices().first(where: { $0.id == uid })?.deviceID
    }

    /// Best-effort guess whether the output (selected UID, or system default when empty) is headphones/earbuds,
    /// i.e. TTS will NOT leak back into the microphone.
    public static func isLikelyHeadphones(outputUID: String) -> Bool {
        let devices = outputDevices()
        let device = outputUID.isEmpty
            ? devices.first(where: \.isDefault)
            : devices.first(where: { $0.id == outputUID })
        guard let device else { return false }

        let lower = device.name.lowercased()
        let nameHints = ["airpods", "headphone", "headset", "earbud", "buds", "耳机", "beats", "wh-", "wf-", "bose qc"]
        if nameHints.contains(where: { lower.contains($0) }) {
            return true
        }

        var transport: UInt32 = 0
        var size = UInt32(MemoryLayout<UInt32>.size)
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyTransportType,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        if AudioObjectGetPropertyData(device.deviceID, &address, 0, nil, &size, &transport) == noErr {
            if transport == kAudioDeviceTransportTypeBluetooth || transport == kAudioDeviceTransportTypeBluetoothLE {
                return true
            }
            if transport == kAudioDeviceTransportTypeBuiltIn {
                var dataSource: UInt32 = 0
                var dsSize = UInt32(MemoryLayout<UInt32>.size)
                var dsAddress = AudioObjectPropertyAddress(
                    mSelector: kAudioDevicePropertyDataSource,
                    mScope: kAudioDevicePropertyScopeOutput,
                    mElement: kAudioObjectPropertyElementMain
                )
                if AudioObjectGetPropertyData(device.deviceID, &dsAddress, 0, nil, &dsSize, &dataSource) == noErr,
                   dataSource == 0x6864_706E { // 'hdpn'
                    return true
                }
            }
        }
        return false
    }

    public static func defaultInputDeviceUID() -> String? {
        var deviceID = AudioDeviceID(kAudioObjectUnknown)
        var size = UInt32(MemoryLayout<AudioDeviceID>.size)
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultInputDevice,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        guard AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject),
            &address,
            0,
            nil,
            &size,
            &deviceID
        ) == noErr, deviceID != kAudioObjectUnknown else {
            return nil
        }
        return readStringProperty(deviceID, selector: kAudioDevicePropertyDeviceUID)
    }

    public static func inputDevices() -> [AudioInputDevice] {
        let defaultUID = defaultInputDeviceUID()

        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDevices,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(
            AudioObjectID(kAudioObjectSystemObject),
            &address,
            0,
            nil,
            &size
        ) == noErr, size > 0 else {
            return []
        }

        let count = Int(size) / MemoryLayout<AudioDeviceID>.size
        var deviceIDs = [AudioDeviceID](repeating: kAudioObjectUnknown, count: count)
        guard AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject),
            &address,
            0,
            nil,
            &size,
            &deviceIDs
        ) == noErr else {
            return []
        }

        let virtualKeywords = ["blackhole", "loopback", "soundflower", "vb-cable", "steam", "virtual", "aggregate", "teams audio", "zoomaudio"]
        var devices: [AudioInputDevice] = []

        for devID in deviceIDs where devID != kAudioObjectUnknown {
            let channels = channelCount(devID, scope: kAudioDevicePropertyScopeInput)
            guard channels > 0,
                  let uid = readStringProperty(devID, selector: kAudioDevicePropertyDeviceUID),
                  let name = readStringProperty(devID, selector: kAudioObjectPropertyName) else {
                continue
            }
            if uid.hasPrefix("com.ivan.LiveSub.aggregate.") { continue }
            let lower = name.lowercased()
            let isVirtual = virtualKeywords.contains { lower.contains($0) }
            devices.append(AudioInputDevice(
                id: uid,
                deviceID: devID,
                name: name,
                channelCount: channels,
                isDefault: uid == defaultUID,
                isVirtual: isVirtual
            ))
        }

        return devices.sorted { lhs, rhs in
            // Prefer real microphones above virtual speakers/drivers, then default, then name
            if lhs.isVirtual != rhs.isVirtual { return !lhs.isVirtual }
            if lhs.isDefault != rhs.isDefault { return lhs.isDefault }
            return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedAscending
        }
    }

    public static func inputDeviceID(forUID uid: String) -> AudioDeviceID? {
        guard !uid.isEmpty else { return nil }
        return inputDevices().first(where: { $0.id == uid })?.deviceID
    }

    public static func systemEnglishVoices() -> [LocalVoiceOption] {
        let preferredNames = ["Samantha", "Daniel", "Karen", "Ava", "Zoe", "Alex", "Nicky", "Aaron", "Serena", "Moira"]
        let raw = AVSpeechSynthesisVoice.speechVoices().filter { $0.language.lowercased().hasPrefix("en") }

        var seen = Set<String>()
        var options: [LocalVoiceOption] = []
        for voice in raw {
            guard !seen.contains(voice.identifier) else { continue }
            seen.insert(voice.identifier)
            let qualityTag = voice.quality == .premium ? " [Premium]" : (voice.quality == .enhanced ? " [Enhanced]" : "")
            options.append(LocalVoiceOption(
                id: voice.identifier,
                voiceName: voice.name,
                displayName: "\(voice.name) (\(voice.language))\(qualityTag)",
                language: voice.language
            ))
        }

        return options.sorted { lhs, rhs in
            let lPref = preferredNames.firstIndex { lhs.displayName.hasPrefix($0) } ?? 999
            let rPref = preferredNames.firstIndex { rhs.displayName.hasPrefix($0) } ?? 999
            if lPref != rPref { return lPref < rPref }
            return lhs.displayName.localizedCaseInsensitiveCompare(rhs.displayName) == .orderedAscending
        }
    }

    public static func detectKokoroInstallation() -> KokoroInstallation? {
        let fm = FileManager.default
        let home = fm.homeDirectoryForCurrentUser
        let candidates: [URL] = [
            home.appendingPathComponent("Library/Application Support/Memo/plugins/memo-extension-kokoro"),
            URL(fileURLWithPath: "/usr/local/share/kokoro"),
            URL(fileURLWithPath: "/opt/homebrew/share/kokoro")
        ]

        for root in candidates {
            let cli = root.appendingPathComponent("kokoro-cli")
            let model = root.appendingPathComponent("models/kokoro-v1_0.pth")
            let config = root.appendingPathComponent("config.json")
            let voicesDir = root.appendingPathComponent("voices")

            guard fm.isExecutableFile(atPath: cli.path),
                  fm.fileExists(atPath: model.path),
                  fm.fileExists(atPath: config.path),
                  fm.fileExists(atPath: voicesDir.path) else {
                continue
            }

            let voiceFiles = (try? fm.contentsOfDirectory(at: voicesDir, includingPropertiesForKeys: nil)) ?? []
            let voices: [LocalVoiceOption] = voiceFiles
                .filter { $0.pathExtension == "pt" }
                .map { url in
                    let voiceID = url.deletingPathExtension().lastPathComponent
                    let accent = voiceID.hasPrefix("b") ? "en-GB" : "en-US"
                    let gender = voiceID.dropFirst().first == "m" ? "男声" : "女声"
                    let accentTag = voiceID.hasPrefix("b") ? "英音" : "美音"
                    let prettyName = voiceID.split(separator: "_").last.map { String($0).capitalized } ?? voiceID
                    return LocalVoiceOption(
                        id: voiceID,
                        displayName: "\(prettyName) · \(accentTag)\(gender) (\(voiceID))",
                        language: accent
                    )
                }
                .sorted { lhs, rhs in
                    let priority = ["af_heart", "af_bella", "am_adam", "am_michael", "af_sarah", "bf_emma", "bm_george"]
                    let li = priority.firstIndex(of: lhs.id) ?? 999
                    let ri = priority.firstIndex(of: rhs.id) ?? 999
                    if li != ri { return li < ri }
                    return lhs.id < rhs.id
                }

            return KokoroInstallation(
                rootDirectory: root,
                cliPath: cli,
                modelPath: model,
                configPath: config,
                voicesDirectory: voicesDir,
                availableVoices: voices
            )
        }
        return nil
    }

    private static func hasOutputChannels(_ deviceID: AudioDeviceID) -> Bool {
        channelCount(deviceID, scope: kAudioDevicePropertyScopeOutput) > 0
    }

    private static func channelCount(_ deviceID: AudioDeviceID, scope: AudioObjectPropertyScope) -> Int {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyStreamConfiguration,
            mScope: scope,
            mElement: kAudioObjectPropertyElementMain
        )
        var size: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(deviceID, &address, 0, nil, &size) == noErr, size > 0 else {
            return 0
        }
        let raw = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: MemoryLayout<AudioBufferList>.alignment)
        defer { raw.deallocate() }
        let abl = raw.assumingMemoryBound(to: AudioBufferList.self)
        guard AudioObjectGetPropertyData(deviceID, &address, 0, nil, &size, abl) == noErr else {
            return 0
        }
        let buffers = UnsafeMutableAudioBufferListPointer(abl)
        return buffers.reduce(0) { $0 + Int($1.mNumberChannels) }
    }

    private static func readStringProperty(_ deviceID: AudioDeviceID, selector: AudioObjectPropertySelector) -> String? {
        var address = AudioObjectPropertyAddress(
            mSelector: selector,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var cfStr: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        guard AudioObjectGetPropertyData(deviceID, &address, 0, nil, &size, &cfStr) == noErr,
              let value = cfStr?.takeRetainedValue() else {
            return nil
        }
        return value as String
    }
}
