import Foundation

/// Thread-safe, lightweight diagnostic logger writing to `/tmp/livesub-runtime.log`
/// (truncated on app launch; never logs API keys).
public enum LiveSubLogger {
    private static let queue = DispatchQueue(label: "com.ivan.LiveSub.logger")
    private static let logURL = URL(fileURLWithPath: "/tmp/livesub-runtime.log")
    private static let initialized: Bool = {
        try? "".write(to: logURL, atomically: true, encoding: .utf8)
        return true
    }()

    public static func log(_ category: String, _ message: String) {
        _ = initialized
        let ts = String(format: "%.3f", Date().timeIntervalSince1970)
        let line = "[\(ts)] [\(category)] \(message)\n"
        queue.async {
            if let handle = try? FileHandle(forWritingTo: logURL) {
                defer { try? handle.close() }
                _ = try? handle.seekToEnd()
                if let data = line.data(using: .utf8) {
                    try? handle.write(contentsOf: data)
                }
            } else {
                try? line.write(to: logURL, atomically: true, encoding: .utf8)
            }
        }
    }
}

/// Prevents BOTH acoustic feedback loops (room speaker leaking back into desktop mic)
/// AND autoregressive neural model repetition loops ("Da. Da. Da." -> "Yes. Yes. Yes.").
public final class EchoLoopGuard: @unchecked Sendable {
    private struct SpokenEntry {
        let timestamp: Date
        let normalizedTokens: Set<String>
        let rawLower: String
    }

    private let lock = NSLock()
    private var recentSpoken: [SpokenEntry] = []
    private var recentShortClauses: [(timestamp: Date, clause: String)] = []
    private var recentInputs: [(timestamp: Date, text: String)] = []
    private let windowSeconds: TimeInterval

    public init(windowSeconds: TimeInterval = 10.0) {
        self.windowSeconds = windowSeconds
    }

    public func recordSpokenTTS(_ text: String, now: Date = Date()) {
        let lower = text.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        guard !lower.isEmpty else { return }
        let tokens = Self.tokenize(lower)
        guard !tokens.isEmpty else { return }

        lock.withLock {
            pruneLocked(now: now)
            recentSpoken.append(SpokenEntry(timestamp: now, normalizedTokens: tokens, rawLower: lower))
            if recentSpoken.count > 40 {
                recentSpoken.removeFirst(recentSpoken.count - 40)
            }
        }
    }

    /// Detects runaway model repetition loops such as "Yes. Yes. Yes." or "Da. Da. Da.".
    /// Returns `true` when the same short clause repeats >= 3 times within 6 seconds.
    public func recordAndDetectRepetitionLoop(_ text: String, now: Date = Date()) -> Bool {
        let clauses = Self.extractShortClauses(text)
        guard !clauses.isEmpty else { return false }

        return lock.withLock {
            recentShortClauses.removeAll { now.timeIntervalSince($0.timestamp) > 6.0 }
            for clause in clauses {
                recentShortClauses.append((now, clause))
            }
            if recentShortClauses.count > 30 {
                recentShortClauses.removeFirst(recentShortClauses.count - 30)
            }

            // Check consecutive identical short clauses at the tail (e.g. "yes", "yes", "yes" or "da", "da", "da")
            guard let lastClause = recentShortClauses.last?.clause else { return false }
            var consecutive = 0
            for item in recentShortClauses.reversed() {
                if item.clause == lastClause {
                    consecutive += 1
                } else {
                    break
                }
            }
            if consecutive >= 3 {
                return true
            }

            // Also check total count of the same short word inside the last 5 seconds
            let sameCount = recentShortClauses.filter { $0.clause == lastClause }.count
            return sameCount >= 4
        }
    }

    public func reset() {
        lock.withLock {
            recentSpoken.removeAll()
            recentShortClauses.removeAll()
            recentInputs.removeAll()
        }
    }

    /// Detects when the mic re-hears our own TTS and the ASR transcribes it back into the source language
    /// (e.g. user says "我想介绍网站内容" -> TTS plays English -> mic hears it -> transcribed as "想介紹網站內容" again).
    /// Strict to avoid dropping genuine speech: only while TTS is audible right now (< 1.2 s), fragment >= 4 chars,
    /// and >= 80% of its character bigrams already appeared in what the user said 2–15 s earlier.
    public func detectRepeatedUtteranceEcho(_ text: String, secondsSinceAudible: TimeInterval, now: Date = Date()) -> Bool {
        let cleaned = Self.normalizeForBigrams(text)
        return lock.withLock {
            recentInputs.removeAll { now.timeIntervalSince($0.timestamp) > 15.0 }
            defer {
                if !cleaned.isEmpty {
                    recentInputs.append((now, cleaned))
                    if recentInputs.count > 60 {
                        recentInputs.removeFirst(recentInputs.count - 60)
                    }
                }
            }
            guard secondsSinceAudible < 1.2, cleaned.count >= 4 else { return false }

            let earlier = recentInputs
                .filter { now.timeIntervalSince($0.timestamp) >= 2.0 }
                .map(\.text)
                .joined()
            guard earlier.count >= 4 else { return false }

            let current = Self.bigrams(cleaned)
            guard !current.isEmpty else { return false }
            let earlierSet = Self.bigrams(earlier)
            let overlap = Double(current.intersection(earlierSet).count) / Double(current.count)
            return overlap >= 0.8
        }
    }

    private static func normalizeForBigrams(_ text: String) -> String {
        var out = ""
        for ch in text.lowercased() where ch.isLetter || ch.isNumber {
            out.append(Self.toSimplified(ch))
        }
        return out
    }

    /// Minimal Traditional -> Simplified folding for common characters so echoes match across scripts.
    private static func toSimplified(_ ch: Character) -> Character {
        let s = String(ch)
        if let folded = s.applyingTransform(StringTransform("Hant-Hans"), reverse: false), let first = folded.first {
            return first
        }
        return ch
    }

    private static func bigrams(_ s: String) -> Set<String> {
        let chars = Array(s)
        guard chars.count >= 2 else { return chars.isEmpty ? [] : [String(chars)] }
        var set = Set<String>()
        for i in 0..<(chars.count - 1) {
            set.insert(String(chars[i]) + String(chars[i + 1]))
        }
        return set
    }

    /// Returns `true` when incoming speech on the local track is likely our own speaker TTS leaking back
    /// into the microphone (e.g. English echo or misheard 1-2 letter syllable like "Da." while TTS plays).
    public func isLikelySelfEcho(
        inputText: String,
        detectedLanguageCode: String?,
        targetLanguageCode: String,
        echoTargetLanguage: Bool,
        isTTSRecentlyActive: Bool,
        now: Date = Date()
    ) -> Bool {
        let trimmed = inputText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return false }

        // 1. Target-language & short-syllable echo check on non-English -> English track
        if !echoTargetLanguage && targetLanguageCode.lowercased().hasPrefix("en") {
            let hasCJK = Self.containsCJK(trimmed)
            if !hasCJK {
                if let lang = detectedLanguageCode?.lowercased(), lang.hasPrefix("en") {
                    return true
                }
                // While speaker TTS is actively playing or just finished, ANY non-CJK Latin snippet
                // (including 2-letter misheard echoes like "Da.", "Ja.", "Ya.") is speaker feedback.
                if isTTSRecentlyActive && Self.isPredominantlyLatin(trimmed) {
                    return true
                }
            }
        }

        // 2. Fuzzy token-overlap fingerprint check against phrases our own TTS spoke in the last 10 s
        let incomingTokens = Self.tokenize(trimmed.lowercased())
        guard !incomingTokens.isEmpty else { return false }

        return lock.withLock {
            pruneLocked(now: now)
            guard !recentSpoken.isEmpty else { return false }

            var recentUnion = Set<String>()
            for entry in recentSpoken {
                recentUnion.formUnion(entry.normalizedTokens)
            }
            let overlapCount = incomingTokens.intersection(recentUnion).count
            let overlapRatio = Double(overlapCount) / Double(incomingTokens.count)

            if incomingTokens.count >= 2 && overlapRatio >= 0.45 {
                return true
            }
            if incomingTokens.count == 1, isTTSRecentlyActive, overlapCount == 1 {
                return true
            }
            return false
        }
    }

    private func pruneLocked(now: Date) {
        recentSpoken.removeAll { now.timeIntervalSince($0.timestamp) > windowSeconds }
    }

    public static func containsCJK(_ text: String) -> Bool {
        for scalar in text.unicodeScalars {
            let v = scalar.value
            if (0x4E00...0x9FFF).contains(v) || (0x3400...0x4DBF).contains(v) ||
                (0x3040...0x30FF).contains(v) || (0xAC00...0xD7AF).contains(v) {
                return true
            }
        }
        return false
    }

    private static func isPredominantlyLatin(_ text: String) -> Bool {
        var latin = 0
        var letters = 0
        for scalar in text.unicodeScalars {
            if CharacterSet.letters.contains(scalar) {
                letters += 1
                if (0x0041...0x024F).contains(scalar.value) {
                    latin += 1
                }
            }
        }
        return letters >= 1 && Double(latin) / Double(letters) >= 0.80
    }

    private static func extractShortClauses(_ text: String) -> [String] {
        let separators = CharacterSet(charactersIn: ".!?。！？,，;\n")
        return text
            .lowercased()
            .components(separatedBy: separators)
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { !$0.isEmpty && $0.count <= 24 }
    }

    private static func tokenize(_ lowerText: String) -> Set<String> {
        let separators = CharacterSet.alphanumerics.inverted
        let parts = lowerText.components(separatedBy: separators).filter { $0.count >= 2 }
        return Set(parts)
    }
}
