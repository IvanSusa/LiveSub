import Foundation

/// Accumulates streaming incremental transcription fragments for each speaker track,
/// pairs original speech with live translation, and automatically splits long monologues
/// into readable subtitle bubbles.
public struct TranscriptAccumulator: Sendable {
    public private(set) var history: [SubtitleSegment] = []
    public private(set) var activeSegments: [SpeakerTrack: SubtitleSegment] = [:]

    private var lastUpdateAt: [SpeakerTrack: Date] = [:]
    private let maxMonologueLength: Int
    private let pauseSplitInterval: TimeInterval

    public init(maxMonologueLength: Int = 160, pauseSplitInterval: TimeInterval = 3.0) {
        self.maxMonologueLength = maxMonologueLength
        self.pauseSplitInterval = pauseSplitInterval
    }

    public var allVisibleSegments: [SubtitleSegment] {
        var combined = history
        let actives = activeSegments.values
            .filter(\.hasVisibleText)
            .sorted { $0.timestamp < $1.timestamp }
        combined.append(contentsOf: actives)
        return combined
    }

    public mutating func appendInputTranscript(
        speaker: SpeakerTrack,
        speakerID: String? = nil,
        speakerLabel: String? = nil,
        speakerColorIndex: Int? = nil,
        text: String,
        languageCode: String?,
        targetLanguageCode: String,
        now: Date = Date()
    ) {
        let cleaned = text.replacingOccurrences(of: "\n", with: " ")
        guard !cleaned.trimmingCharacters(in: .whitespaces).isEmpty else { return }

        splitIfPausedLongEnough(speaker: speaker, now: now)

        var segment = activeSegments[speaker] ?? SubtitleSegment(
            speaker: speaker,
            speakerID: speakerID,
            speakerLabel: speakerLabel,
            speakerColorIndex: speakerColorIndex,
            timestamp: now,
            sourceLanguageCode: languageCode,
            targetLanguageCode: targetLanguageCode,
            originalText: "",
            translatedText: "",
            isFinal: false
        )

        if let sid = speakerID { segment.speakerID = sid }
        if let label = speakerLabel { segment.speakerLabel = label }
        if let colorIdx = speakerColorIndex { segment.speakerColorIndex = colorIdx }
        if let lang = languageCode, !lang.isEmpty {
            segment.sourceLanguageCode = lang
        }
        segment.originalText = Self.mergeFragment(existing: segment.originalText, incoming: cleaned)
        activeSegments[speaker] = segment
        lastUpdateAt[speaker] = now

        splitIfMonologueComplete(speaker: speaker)
    }

    public mutating func appendOutputTranscript(
        speaker: SpeakerTrack,
        speakerID: String? = nil,
        speakerLabel: String? = nil,
        speakerColorIndex: Int? = nil,
        text: String,
        targetLanguageCode: String,
        now: Date = Date()
    ) {
        let cleaned = text.replacingOccurrences(of: "\n", with: " ")
        guard !cleaned.trimmingCharacters(in: .whitespaces).isEmpty else { return }

        var segment = activeSegments[speaker] ?? SubtitleSegment(
            speaker: speaker,
            speakerID: speakerID,
            speakerLabel: speakerLabel,
            speakerColorIndex: speakerColorIndex,
            timestamp: now,
            sourceLanguageCode: nil,
            targetLanguageCode: targetLanguageCode,
            originalText: "",
            translatedText: "",
            isFinal: false
        )

        if let sid = speakerID { segment.speakerID = sid }
        if let label = speakerLabel { segment.speakerLabel = label }
        if let colorIdx = speakerColorIndex { segment.speakerColorIndex = colorIdx }
        segment.translatedText = Self.mergeFragment(existing: segment.translatedText, incoming: cleaned)
        activeSegments[speaker] = segment
        lastUpdateAt[speaker] = now

        splitIfMonologueComplete(speaker: speaker)
    }

    public mutating func updateActiveSpeaker(
        track: SpeakerTrack,
        speakerID: String,
        speakerLabel: String,
        colorIndex: Int,
        splitIfDifferent: Bool
    ) {
        if var active = activeSegments[track] {
            if splitIfDifferent && active.speakerID != speakerID && active.hasVisibleText && !active.translatedText.isEmpty {
                finalizeTurn(speaker: track)
            } else {
                active.speakerID = speakerID
                active.speakerLabel = speakerLabel
                active.speakerColorIndex = colorIndex
                activeSegments[track] = active
            }
        }
    }

    public mutating func renameSpeaker(speakerID: String, newName: String) {
        let trimmed = newName.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        for idx in history.indices where history[idx].speakerID == speakerID {
            history[idx].speakerLabel = trimmed
        }
        for track in SpeakerTrack.allCases {
            if var active = activeSegments[track], active.speakerID == speakerID {
                active.speakerLabel = trimmed
                activeSegments[track] = active
            }
        }
    }

    public mutating func finalizeTurn(speaker: SpeakerTrack) {
        guard var segment = activeSegments.removeValue(forKey: speaker) else { return }
        lastUpdateAt.removeValue(forKey: speaker)
        segment.originalText = segment.originalText.trimmingCharacters(in: .whitespacesAndNewlines)
        segment.translatedText = segment.translatedText.trimmingCharacters(in: .whitespacesAndNewlines)
        guard segment.hasVisibleText else { return }
        segment.isFinal = true
        history.append(segment)
    }

    public mutating func finalizeAll() {
        for speaker in SpeakerTrack.allCases {
            finalizeTurn(speaker: speaker)
        }
    }

    public mutating func clear() {
        history.removeAll()
        activeSegments.removeAll()
        lastUpdateAt.removeAll()
    }

    private mutating func splitIfPausedLongEnough(speaker: SpeakerTrack, now: Date) {
        guard let last = lastUpdateAt[speaker],
              let active = activeSegments[speaker],
              active.hasVisibleText,
              now.timeIntervalSince(last) >= pauseSplitInterval,
              !active.translatedText.isEmpty else {
            return
        }
        finalizeTurn(speaker: speaker)
    }

    private mutating func splitIfMonologueComplete(speaker: SpeakerTrack) {
        guard let active = activeSegments[speaker] else { return }
        let longest = max(active.originalText.count, active.translatedText.count)
        guard longest >= maxMonologueLength else { return }

        let targetCheck = active.translatedText.isEmpty ? active.originalText : active.translatedText
        if Self.endsWithSentenceBoundary(targetCheck) {
            finalizeTurn(speaker: speaker)
        }
    }

    public static func mergeFragment(existing: String, incoming: String) -> String {
        guard !existing.isEmpty else {
            return incoming.trimmingCharacters(in: .whitespaces)
        }
        let incomingTrimmed = incoming
        if incomingTrimmed.isEmpty { return existing }

        // If the server sends a cumulative prefix replacement (interim style), replace cleanly.
        if incomingTrimmed.count > existing.count, incomingTrimmed.hasPrefix(existing) {
            return incomingTrimmed
        }

        // Preserve native spacing without adding spurious spaces around CJK characters or punctuation.
        let lastChar = existing.last
        let firstChar = incomingTrimmed.first
        let needsSpace: Bool
        if let l = lastChar, let f = firstChar {
            let lSpace = l.isWhitespace
            let fSpace = f.isWhitespace
            let fPunct = isTrailingPunctuation(f)
            let bothASCIIWord = l.isASCII && f.isASCII && (l.isLetter || l.isNumber) && (f.isLetter || f.isNumber)
            let afterEnglishPunct = l.isASCII && [".", ",", "!", "?", ";", ":"].contains(l) && f.isASCII && (f.isLetter || f.isNumber)
            needsSpace = !lSpace && !fSpace && !fPunct && (bothASCIIWord || afterEnglishPunct)
        } else {
            needsSpace = false
        }

        return needsSpace ? (existing + " " + incomingTrimmed) : (existing + incomingTrimmed)
    }

    private static func isTrailingPunctuation(_ ch: Character) -> Bool {
        let punct: Set<Character> = [".", ",", "!", "?", ";", ":", "。", "，", "！", "？", "；", "：", "、", ")", "）", "]", "】", "\"", "”", "'", "’"]
        return punct.contains(ch)
    }

    private static func endsWithSentenceBoundary(_ text: String) -> Bool {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let last = trimmed.last else { return false }
        let boundaries: Set<Character> = [".", "!", "?", "。", "！", "？"]
        return boundaries.contains(last)
    }
}

public enum TranscriptExporter {
    public static func toMarkdown(segments: [SubtitleSegment], meetingTitle: String = "会议双语记录") -> String {
        let headerFormatter = DateFormatter()
        headerFormatter.dateFormat = "yyyy-MM-dd HH:mm"

        let timeFormatter = DateFormatter()
        timeFormatter.dateFormat = "HH:mm:ss"

        var lines: [String] = [
            "# \(meetingTitle)",
            "",
            "- 生成时间：\(headerFormatter.string(from: Date()))",
            "- 对话条数：\(segments.count)",
            "",
            "---",
            ""
        ]

        for seg in segments where seg.hasVisibleText {
            let time = timeFormatter.string(from: seg.timestamp)
            let langTag = seg.sourceLanguageCode.map { " (\($0) → \(seg.targetLanguageCode))" } ?? " (→ \(seg.targetLanguageCode))"
            lines.append("### [\(time)] **\(seg.speakerLabel)**\(langTag)")
            if !seg.translatedText.isEmpty {
                lines.append("**译文：** \(seg.translatedText)")
            }
            if !seg.originalText.isEmpty {
                lines.append("> 原文：\(seg.originalText)")
            }
            lines.append("")
        }
        return lines.joined(separator: "\n")
    }

    public static func toPlainText(segments: [SubtitleSegment]) -> String {
        let timeFormatter = DateFormatter()
        timeFormatter.dateFormat = "HH:mm:ss"

        return segments.filter(\.hasVisibleText).map { seg in
            let time = timeFormatter.string(from: seg.timestamp)
            var parts: [String] = ["[\(time)] [\(seg.speakerLabel)]"]
            if !seg.translatedText.isEmpty {
                parts.append("译文: \(seg.translatedText)")
            }
            if !seg.originalText.isEmpty {
                parts.append("原文: \(seg.originalText)")
            }
            return parts.joined(separator: "\n")
        }.joined(separator: "\n\n")
    }

    public static func toSRT(segments: [SubtitleSegment]) -> String {
        let valid = segments.filter(\.hasVisibleText)
        guard let start = valid.first?.timestamp else { return "" }

        var blocks: [String] = []
        for (idx, seg) in valid.enumerated() {
            let startOffset = max(0, seg.timestamp.timeIntervalSince(start))
            let endOffset: TimeInterval
            if idx + 1 < valid.count {
                let nextOffset = valid[idx + 1].timestamp.timeIntervalSince(start)
                endOffset = max(startOffset + 1.5, min(nextOffset, startOffset + 8.0))
            } else {
                endOffset = startOffset + 4.0
            }

            var textLines: [String] = []
            if !seg.translatedText.isEmpty {
                textLines.append("[\(seg.speakerLabel)] \(seg.translatedText)")
            }
            if !seg.originalText.isEmpty {
                textLines.append(seg.originalText)
            }
            blocks.append("""
            \(idx + 1)
            \(formatSRTTime(startOffset)) --> \(formatSRTTime(endOffset))
            \(textLines.joined(separator: "\n"))
            """)
        }
        return blocks.joined(separator: "\n\n")
    }

    private static func formatSRTTime(_ seconds: TimeInterval) -> String {
        let totalMs = Int((seconds * 1000).rounded())
        let ms = totalMs % 1000
        let totalSec = totalMs / 1000
        let sec = totalSec % 60
        let min = (totalSec / 60) % 60
        let hr = totalSec / 3600
        return String(format: "%02d:%02d:%02d,%03d", hr, min, sec, ms)
    }
}
