import AppKit
import CoreAudio
import Foundation

/// Lists running macOS apps and CoreAudio process objects so users can tap either
/// all system audio (excluding LiveSub itself) or a single meeting application.
public enum SystemAudioProcessCatalog {
    private static let likelyMeetingKeywords: [String] = [
        "zoom", "teams", "tencent", "wemeet", "meeting", "lark", "feishu",
        "dingtalk", "webex", "slack", "discord", "facetime", "skype",
        "chrome", "safari", "arc", "edge", "firefox", "brave", "wechat", "weixin"
    ]

    public static func currentProcessAudioObjectID() -> AudioObjectID? {
        findAudioObjectID(forPID: ProcessInfo.processInfo.processIdentifier)
    }

    public static func findAudioObjectID(forPID pid: pid_t) -> AudioObjectID? {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyTranslatePIDToProcessObject,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var pidValue = pid
        var objectID: AudioObjectID = kAudioObjectUnknown
        var dataSize = UInt32(MemoryLayout<AudioObjectID>.size)
        let status = AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject),
            &address,
            UInt32(MemoryLayout<pid_t>.size),
            &pidValue,
            &dataSize,
            &objectID
        )
        guard status == noErr, objectID != kAudioObjectUnknown else { return nil }
        return objectID
    }

    public static func allProcessAudioObjectIDs() -> [AudioObjectID] {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyProcessObjectList,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var dataSize: UInt32 = 0
        guard AudioObjectGetPropertyDataSize(
            AudioObjectID(kAudioObjectSystemObject),
            &address,
            0,
            nil,
            &dataSize
        ) == noErr, dataSize > 0 else {
            return []
        }

        let count = Int(dataSize) / MemoryLayout<AudioObjectID>.size
        var objectIDs = [AudioObjectID](repeating: kAudioObjectUnknown, count: count)
        let status = AudioObjectGetPropertyData(
            AudioObjectID(kAudioObjectSystemObject),
            &address,
            0,
            nil,
            &dataSize,
            &objectIDs
        )
        guard status == noErr else { return [] }
        return objectIDs.filter { $0 != kAudioObjectUnknown }
    }

    public static func findAudioObjectIDs(forBundleID bundleID: String) -> [AudioObjectID] {
        guard !bundleID.isEmpty else { return [] }
        var matched = Set<AudioObjectID>()

        for objectID in allProcessAudioObjectIDs() {
            if let procBundle = readBundleID(of: objectID), procBundle == bundleID {
                matched.insert(objectID)
                continue
            }
            if let pid = readPID(of: objectID),
               let app = NSRunningApplication(processIdentifier: pid),
               app.bundleIdentifier == bundleID {
                matched.insert(objectID)
            }
        }

        for app in NSWorkspace.shared.runningApplications where app.bundleIdentifier == bundleID {
            if let objID = findAudioObjectID(forPID: app.processIdentifier) {
                matched.insert(objID)
            }
        }

        return Array(matched)
    }

    public static func runningApps() -> [RunningAudioApp] {
        let selfPID = ProcessInfo.processInfo.processIdentifier
        let selfBundle = Bundle.main.bundleIdentifier

        // Build lookup from bundleID -> active CoreAudio objectID
        var audioObjectByBundle: [String: AudioObjectID] = [:]
        for objID in allProcessAudioObjectIDs() {
            if let bid = readBundleID(of: objID), !bid.isEmpty {
                audioObjectByBundle[bid] = objID
            } else if let pid = readPID(of: objID),
                      let bid = NSRunningApplication(processIdentifier: pid)?.bundleIdentifier,
                      !bid.isEmpty {
                audioObjectByBundle[bid] = objID
            }
        }

        var seenBundleIDs = Set<String>()
        var results: [RunningAudioApp] = []

        for app in NSWorkspace.shared.runningApplications {
            guard app.processIdentifier != selfPID else { continue }
            guard app.activationPolicy == .regular || audioObjectByBundle[app.bundleIdentifier ?? ""] != nil else {
                continue
            }
            guard let bundleID = app.bundleIdentifier, !bundleID.isEmpty else { continue }
            if let selfBundle, bundleID == selfBundle { continue }
            guard !seenBundleIDs.contains(bundleID) else { continue }
            seenBundleIDs.insert(bundleID)

            let name = app.localizedName ?? bundleID
            let lower = (name + " " + bundleID).lowercased()
            let likely = likelyMeetingKeywords.contains { lower.contains($0) }
            let objID = audioObjectByBundle[bundleID]
                ?? findAudioObjectID(forPID: app.processIdentifier)
                ?? 0

            results.append(RunningAudioApp(
                pid: app.processIdentifier,
                audioObjectID: objID,
                name: name,
                bundleID: bundleID,
                isLikelyMeetingApp: likely
            ))
        }

        return results.sorted { lhs, rhs in
            if lhs.isLikelyMeetingApp != rhs.isLikelyMeetingApp {
                return lhs.isLikelyMeetingApp && !rhs.isLikelyMeetingApp
            }
            if (lhs.audioObjectID != 0) != (rhs.audioObjectID != 0) {
                return lhs.audioObjectID != 0
            }
            return lhs.name.localizedCaseInsensitiveCompare(rhs.name) == .orderedAscending
        }
    }

    public static func defaultOutputDeviceUID() -> String? {
        var deviceID = AudioDeviceID(kAudioObjectUnknown)
        var size = UInt32(MemoryLayout<AudioDeviceID>.size)
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioHardwarePropertyDefaultOutputDevice,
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

        var uidAddress = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyDeviceUID,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var cfUID: Unmanaged<CFString>?
        var uidSize = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        let status = AudioObjectGetPropertyData(
            deviceID,
            &uidAddress,
            0,
            nil,
            &uidSize,
            &cfUID
        )
        guard status == noErr, let unwrapped = cfUID?.takeRetainedValue() else { return nil }
        return unwrapped as String
    }

    private static func readPID(of objectID: AudioObjectID) -> pid_t? {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioProcessPropertyPID,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var pid: pid_t = 0
        var size = UInt32(MemoryLayout<pid_t>.size)
        guard AudioObjectGetPropertyData(objectID, &address, 0, nil, &size, &pid) == noErr else {
            return nil
        }
        return pid
    }

    private static func readBundleID(of objectID: AudioObjectID) -> String? {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioProcessPropertyBundleID,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain
        )
        var cfBundle: Unmanaged<CFString>?
        var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
        guard AudioObjectGetPropertyData(objectID, &address, 0, nil, &size, &cfBundle) == noErr,
              let str = cfBundle?.takeRetainedValue() else {
            return nil
        }
        return str as String
    }
}
