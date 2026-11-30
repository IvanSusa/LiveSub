import LiveSubCore
import SwiftUI

enum SpeakerPalette {
    static func color(for segment: SubtitleSegment) -> Color {
        color(track: segment.speaker, colorIndex: segment.speakerColorIndex)
    }

    static func color(track: SpeakerTrack, colorIndex: Int) -> Color {
        if track == .local || colorIndex < 0 {
            return .mint
        }
        let remoteColors: [Color] = [
            .cyan,
            .orange,
            Color(red: 0.74, green: 0.58, blue: 1.0),
            Color(red: 1.0, green: 0.50, blue: 0.70),
            Color(red: 1.0, green: 0.84, blue: 0.36),
            Color(red: 0.44, green: 0.76, blue: 1.0)
        ]
        return remoteColors[abs(colorIndex) % remoteColors.count]
    }
}
