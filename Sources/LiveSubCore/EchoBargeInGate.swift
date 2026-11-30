import Foundation

/// Turn-taking echo gate for speaker playback + open microphone without hardware AEC.
///
/// Smart mode behaves like a human interpreter:
/// - While the user is talking, TTS playback is held (queued, not dropped) so the mic never hears it.
/// - When the user pauses, queued TTS plays; mic chunks at echo level are replaced by digital silence.
/// - If the user starts talking over playback (clearly louder than the learned echo level),
///   playback pauses immediately ("barge-in") and the user's speech (incl. pre-roll) goes through.
public final class EchoBargeInGate: @unchecked Sendable {
    public enum Mode: Sendable {
        case pureFullDuplex
        case smartTurnTaking
        case halfDuplex
    }

    public struct Output: Sendable {
        public let toSend: [Data]
        public let holdPlaybackSeconds: TimeInterval?
        public let didBargeIn: Bool
        public let suppressedEcho: Bool
    }

    private let lock = NSLock()
    private var mode: Mode = .smartTurnTaking

    /// Echo tail after the speaker goes quiet (speaker + Continuity mic latency + room decay).
    public let echoTailSeconds: TimeInterval
    /// How long playback stays held after the user's last speech chunk.
    public let userHoldSeconds: TimeInterval
    /// Minimum chunk level treated as user speech.
    public let userSpeechDB: Double

    private var echoEnvelopeDB: Double = -60
    private var echoStartUptime: TimeInterval = 0
    private var loudStreak = 0
    private var userHoldUntil: TimeInterval = 0
    private var preroll: [Data] = []

    public init(echoTailSeconds: TimeInterval = 0.6, userHoldSeconds: TimeInterval = 0.7, userSpeechDB: Double = -45) {
        self.echoTailSeconds = echoTailSeconds
        self.userHoldSeconds = userHoldSeconds
        self.userSpeechDB = userSpeechDB
    }

    public func setMode(_ newMode: Mode) {
        lock.withLock {
            mode = newMode
            resetLocked()
        }
    }

    public func reset() {
        lock.withLock { resetLocked() }
    }

    public func isSuppressingEcho(secondsSinceAudible: TimeInterval, now: TimeInterval = ProcessInfo.processInfo.systemUptime) -> Bool {
        lock.withLock {
            switch mode {
            case .pureFullDuplex:
                return false
            case .halfDuplex:
                return secondsSinceAudible < echoTailSeconds
            case .smartTurnTaking:
                return now >= userHoldUntil && secondsSinceAudible < echoTailSeconds
            }
        }
    }

    public func process(
        chunk: Data,
        chunkDB: Double,
        secondsSinceAudible: TimeInterval,
        now: TimeInterval = ProcessInfo.processInfo.systemUptime
    ) -> Output {
        lock.withLock {
            let echoActive = secondsSinceAudible < echoTailSeconds
            let silence = Data(repeating: 0, count: chunk.count)

            switch mode {
            case .pureFullDuplex:
                return Output(toSend: [chunk], holdPlaybackSeconds: nil, didBargeIn: false, suppressedEcho: false)

            case .halfDuplex:
                if echoActive {
                    return Output(toSend: [silence], holdPlaybackSeconds: nil, didBargeIn: false, suppressedEcho: true)
                }
                return Output(toSend: [chunk], holdPlaybackSeconds: nil, didBargeIn: false, suppressedEcho: false)

            case .smartTurnTaking:
                // 1. User currently holds the floor: pass everything, keep TTS held while they speak
                if now < userHoldUntil {
                    echoStartUptime = 0
                    loudStreak = 0
                    var hold: TimeInterval? = nil
                    if chunkDB >= userSpeechDB {
                        userHoldUntil = now + userHoldSeconds
                        hold = userHoldSeconds
                    }
                    return Output(toSend: [chunk], holdPlaybackSeconds: hold, didBargeIn: false, suppressedEcho: false)
                }

                // 2. Speaker quiet: normal capture; if user speaks, defer any upcoming TTS
                if !echoActive {
                    echoStartUptime = 0
                    loudStreak = 0
                    preroll.removeAll(keepingCapacity: true)
                    var hold: TimeInterval? = nil
                    if chunkDB >= userSpeechDB {
                        userHoldUntil = now + userHoldSeconds
                        hold = userHoldSeconds
                    }
                    return Output(toSend: [chunk], holdPlaybackSeconds: hold, didBargeIn: false, suppressedEcho: false)
                }

                // 3. Speaker active: treat mic as echo unless user clearly talks over it
                if echoStartUptime == 0 {
                    echoStartUptime = now
                    echoEnvelopeDB = -60
                }
                let echoAge = now - echoStartUptime
                let bargeThreshold = max(-32.0, echoEnvelopeDB + 10.0)

                if echoAge >= 0.3 && chunkDB >= bargeThreshold {
                    loudStreak += 1
                    if loudStreak >= 2 {
                        loudStreak = 0
                        userHoldUntil = now + userHoldSeconds
                        var send = preroll
                        send.append(chunk)
                        preroll.removeAll(keepingCapacity: true)
                        return Output(toSend: send, holdPlaybackSeconds: userHoldSeconds, didBargeIn: true, suppressedEcho: false)
                    }
                } else {
                    loudStreak = 0
                    // Upper envelope of echo level: rise fast, decay slowly
                    if chunkDB > echoEnvelopeDB {
                        echoEnvelopeDB = echoEnvelopeDB * 0.5 + chunkDB * 0.5
                    } else {
                        echoEnvelopeDB = echoEnvelopeDB * 0.95 + chunkDB * 0.05
                    }
                }

                preroll.append(chunk)
                if preroll.count > 3 {
                    preroll.removeFirst(preroll.count - 3)
                }
                return Output(toSend: [silence], holdPlaybackSeconds: nil, didBargeIn: false, suppressedEcho: true)
            }
        }
    }

    private func resetLocked() {
        echoEnvelopeDB = -60
        echoStartUptime = 0
        loudStreak = 0
        userHoldUntil = 0
        preroll.removeAll()
    }
}
