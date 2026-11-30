import AVFoundation
import Foundation

public enum GeminiVoiceServiceError: LocalizedError, Sendable {
    case missingAPIKey
    case server(Int, String)
    case malformedResponse(String)

    public var errorDescription: String? {
        switch self {
        case .missingAPIKey:
            return "请先在设置中填写 Gemini API Key。"
        case .server(let code, let message):
            let lower = message.lowercased()
            if code == 403 || lower.contains("tier") || lower.contains("permission") {
                return "服务器拒绝（\(code)）：\(message)\n提示：音色复刻需要付费层级（Tier 1 及以上）的 Gemini API 项目。"
            }
            if lower.contains("consent") || lower.contains("didn't match") {
                return "授权声明未通过核验（\(code)）：\(message)\n建议：① 先切到右上角「English (en-US)」念一遍英文授权声明（通过率最高，生成后依然支持中英文合成）；② 或在上方把录音麦克风换为 iPhone / USB 清晰麦克风重录两段。"
            }
            return "服务器错误（\(code)）：\(message)"
        case .malformedResponse(let detail):
            return "无法解析服务器返回：\(detail)"
        }
    }
}

public struct ReplicatedVoice: Sendable, Equatable {
    public let id: String
    public let displayName: String
}

public enum SynthesizedAudio: Sendable {
    case wav(Data)
    case pcm24k(Data)
}

/// Thin REST client for Gemini voice replication (`/v1beta/voices`) and replicated-voice TTS
/// (`/v1beta/interactions` with `gemini-3.8-flash-tts`).
public enum GeminiVoiceService {
    public enum ConsentLanguage: String, CaseIterable, Identifiable, Sendable {
        case zhCN = "zh-CN"
        case enUS = "en-US"

        public var id: String { rawValue }

        public var displayName: String {
            switch self {
            case .zhCN: return "中文 (zh-CN)"
            case .enUS: return "English (en-US)"
            }
        }

        public var phrase: String {
            switch self {
            case .zhCN: return GeminiVoiceService.consentPhraseZhCN
            case .enUS: return GeminiVoiceService.consentPhraseEnUS
            }
        }
    }

    public static let ttsModel = "gemini-3.8-flash-tts"
    public static let consentPhraseZhCN = "我是此声音的拥有者并授权谷歌使用此声音创建语音合成模型"
    public static let consentPhraseEnUS = "I am the owner of this voice and I consent to Google using this voice to create a synthetic voice model."

    private static let base = URL(string: "https://generativelanguage.googleapis.com/v1beta")!

    public static func createReplicatedVoice(
        apiKey: String,
        sourceWAV: Data,
        consentWAV: Data,
        displayName: String,
        languageCode: String = "zh-CN"
    ) async throws -> ReplicatedVoice {
        let preparedSource = prepareWAVForUpload(sourceWAV, trimSilence: false)
        let preparedConsent = prepareWAVForUpload(consentWAV, trimSilence: true)

        var voicePayload: [String: Any] = [
            "model": ttsModel,
            "type": "replicated",
            "display_name": displayName,
            "replicated": [
                "source_audio": ["mime_type": "audio/wav", "data": preparedSource.base64EncodedString()],
                "consent_audio": ["mime_type": "audio/wav", "data": preparedConsent.base64EncodedString()]
            ]
        ]
        if !languageCode.isEmpty {
            voicePayload["language_code"] = languageCode
        }

        let body: [String: Any] = [
            "store": true,
            "voice": voicePayload
        ]
        let json = try await post(path: "voices", apiKey: apiKey, body: body, timeout: 90)

        // Accept { id }, { name: "voices/voice_..." }, or nested { voice: { ... } } / { replicated_voice: {...} }
        let candidates: [[String: Any]] = [
            json,
            json["voice"] as? [String: Any] ?? [:],
            json["replicated_voice"] as? [String: Any] ?? [:],
            json["replicatedVoice"] as? [String: Any] ?? [:]
        ]
        for obj in candidates {
            if let id = obj["id"] as? String, !id.isEmpty {
                return ReplicatedVoice(id: id, displayName: (obj["display_name"] as? String) ?? displayName)
            }
            if let name = obj["name"] as? String, name.contains("voice") {
                let id = name.components(separatedBy: "/").last ?? name
                return ReplicatedVoice(id: id, displayName: (obj["display_name"] as? String) ?? displayName)
            }
        }
        throw GeminiVoiceServiceError.malformedResponse(String(describing: json.keys.sorted()))
    }

    /// Encodes mono 16-bit little-endian PCM samples into a strict 44-byte canonical RIFF/WAVE file
    /// (no Apple CoreAudio `JUNK` or `FLLR` padding chunks).
    public static func encodeCanonicalWAV(samples: [Int16], sampleRate: UInt32 = 24_000) -> Data {
        let dataByteCount = UInt32(samples.count * 2)
        let riffChunkSize = 36 + dataByteCount
        let byteRate = sampleRate * 2 // 1 ch * 16-bit
        let blockAlign: UInt16 = 2
        let bitsPerSample: UInt16 = 16

        var wav = Data(capacity: 44 + Int(dataByteCount))
        wav.append(contentsOf: [0x52, 0x49, 0x46, 0x46]) // "RIFF"
        var le = riffChunkSize.littleEndian
        wav.append(Data(bytes: &le, count: 4))
        wav.append(contentsOf: [0x57, 0x41, 0x56, 0x45]) // "WAVE"
        wav.append(contentsOf: [0x66, 0x6D, 0x74, 0x20]) // "fmt "
        var fmtSize = UInt32(16).littleEndian
        wav.append(Data(bytes: &fmtSize, count: 4))
        var audioFormat = UInt16(1).littleEndian // PCM
        wav.append(Data(bytes: &audioFormat, count: 2))
        var channels = UInt16(1).littleEndian
        wav.append(Data(bytes: &channels, count: 2))
        var srLE = sampleRate.littleEndian
        wav.append(Data(bytes: &srLE, count: 4))
        var brLE = byteRate.littleEndian
        wav.append(Data(bytes: &brLE, count: 4))
        var baLE = blockAlign.littleEndian
        wav.append(Data(bytes: &baLE, count: 2))
        var bpsLE = bitsPerSample.littleEndian
        wav.append(Data(bytes: &bpsLE, count: 2))
        wav.append(contentsOf: [0x64, 0x61, 0x74, 0x61]) // "data"
        var dataSizeLE = dataByteCount.littleEndian
        wav.append(Data(bytes: &dataSizeLE, count: 4))

        samples.withUnsafeBytes { raw in
            wav.append(contentsOf: raw)
        }
        return wav
    }

    /// Gently peak-normalizes a 24 kHz mono 16-bit WAV (pure constant linear gain, max +14 dB, target -1.8 dBFS)
    /// and re-packs it as a clean 44-byte canonical PCM WAV without Apple `JUNK`/`FLLR` chunks.
    /// When `trimSilence` is true, trims excessive leading/trailing dead air while preserving clean 200 ms padding.
    public static func prepareWAVForUpload(_ wavData: Data, trimSilence: Bool) -> Data {
        let tmpIn = FileManager.default.temporaryDirectory
            .appendingPathComponent("livesub-norm-in-\(UUID().uuidString).wav")
        defer {
            try? FileManager.default.removeItem(at: tmpIn)
        }

        do {
            try wavData.write(to: tmpIn)
            let reader = try AVAudioFile(
                forReading: tmpIn,
                commonFormat: .pcmFormatInt16,
                interleaved: true
            )
            let sr = Int(reader.fileFormat.sampleRate)
            guard sr > 0, reader.length > 0 else { return wavData }

            let fmt = reader.processingFormat
            let frameCount = AVAudioFrameCount(reader.length)
            guard let buf = AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: frameCount) else { return wavData }
            try reader.read(into: buf)
            let count = Int(buf.frameLength)
            guard count > 0, let ptr = buf.int16ChannelData?[0] else { return wavData }

            var samples = Array(UnsafeBufferPointer(start: ptr, count: count))
            var maxAbs: Int32 = 0
            for s in samples {
                let a = abs(Int32(s))
                if a > maxAbs { maxAbs = a }
            }
            guard maxAbs > 64 else { return wavData }

            // Linear peak normalization: target ~26,500 (~-1.8 dBFS), capped at 5.0x (+14 dB)
            let targetPeak: Double = 26_500.0
            let gain = min(5.0, max(1.0, targetPeak / Double(maxAbs)))
            if gain > 1.05 {
                for i in samples.indices {
                    let scaled = Int32((Double(samples[i]) * gain).rounded())
                    samples[i] = Int16(max(-32_767, min(32_767, scaled)))
                }
            }

            // Optional leading/trailing silence trim (only for consent clip)
            var sliceStart = 0
            var sliceEnd = samples.count
            if trimSilence && samples.count > sr {
                let threshold: Int32 = 450 // ~-37 dBFS post-normalization
                let padStart = sr / 5      // 200 ms lead-in
                let padEnd = sr / 4        // 250 ms tail
                if let firstVoice = samples.firstIndex(where: { abs(Int32($0)) >= threshold }),
                   let lastVoice = samples.lastIndex(where: { abs(Int32($0)) >= threshold }),
                   lastVoice > firstVoice {
                    let candidateStart = max(0, firstVoice - padStart)
                    let candidateEnd = min(samples.count, lastVoice + padEnd)
                    // Keep at least 1.5 seconds of audio
                    if candidateEnd - candidateStart >= (sr * 3) / 2 {
                        sliceStart = candidateStart
                        sliceEnd = candidateEnd
                    }
                }
            }

            let trimmed = Array(samples[sliceStart..<sliceEnd])
            let result = encodeCanonicalWAV(samples: trimmed, sampleRate: UInt32(sr))
            LiveSubLogger.log(
                "MyVoice",
                String(
                    format: "prepared canonical WAV trim=%@ peak=%d gain=%.2fx dur=%.2fs->%.2fs bytes=%d",
                    trimSilence ? "yes" : "no",
                    maxAbs,
                    gain,
                    Double(samples.count) / Double(sr),
                    Double(trimmed.count) / Double(sr),
                    result.count
                )
            )
            return result
        } catch {
            return wavData
        }
    }

    public static func deleteVoice(apiKey: String, voiceID: String) async throws {
        let key = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty else { throw GeminiVoiceServiceError.missingAPIKey }
        var req = URLRequest(url: base.appendingPathComponent("voices").appendingPathComponent(voiceID))
        req.httpMethod = "DELETE"
        req.setValue(key, forHTTPHeaderField: "x-goog-api-key")
        req.timeoutInterval = 30
        let (data, resp) = try await URLSession.shared.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) || code == 404 else {
            throw GeminiVoiceServiceError.server(code, errorMessage(from: data))
        }
    }

    public static func synthesize(
        apiKey: String,
        voiceID: String,
        text: String,
        languageCode: String = "en-US",
        style: String = "clear, concise, natural spoken English"
    ) async throws -> SynthesizedAudio {
        var speechEntry: [String: Any] = ["voice": voiceID]
        if !languageCode.isEmpty {
            speechEntry["language"] = languageCode
        }
        let body: [String: Any] = [
            "model": ttsModel,
            "input": [[
                "type": "user_input",
                "content": [[
                    "type": "text",
                    "text": text,
                    "annotations": [["type": "speech_metadata", "style": style]]
                ]]
            ]],
            "response_format": ["type": "audio"],
            "generation_config": [
                "speech_config": [speechEntry]
            ]
        ]

        let json: [String: Any]
        do {
            json = try await post(path: "interactions", apiKey: apiKey, body: body, timeout: 45)
        } catch GeminiVoiceServiceError.server(400, let msg) where msg.lowercased().contains("language") && !languageCode.isEmpty {
            // Defensive fallback if an endpoint revision rejects speech_config.language
            var fallbackBody = body
            fallbackBody["generation_config"] = ["speech_config": [["voice": voiceID]]]
            json = try await post(path: "interactions", apiKey: apiKey, body: fallbackBody, timeout: 45)
        }

        guard let b64 = findLastAudioData(in: json), let audio = Data(base64Encoded: b64), !audio.isEmpty else {
            throw GeminiVoiceServiceError.malformedResponse("未找到音频数据")
        }
        if audio.count > 12, audio.prefix(4) == Data("RIFF".utf8) {
            return .wav(audio)
        }
        return .pcm24k(audio)
    }

    /// Computes audio duration (in seconds) of a returned `SynthesizedAudio` clip.
    public static func audioDurationSeconds(_ audio: SynthesizedAudio) -> Double? {
        switch audio {
        case .pcm24k(let data):
            return Double(data.count) / (24_000.0 * 2.0)
        case .wav(let data):
            return wavDurationSeconds(data)
        }
    }

    /// Parses duration of a standard PCM WAV buffer without touching disk.
    public static func wavDurationSeconds(_ data: Data) -> Double? {
        guard data.count >= 44, data.prefix(4) == Data("RIFF".utf8) else { return nil }
        var pos = 12
        var byteRate: UInt32 = 0
        var dataSize: UInt32 = 0
        while pos + 8 <= data.count {
            let cid = data.subdata(in: pos..<(pos + 4))
            let csz = data.subdata(in: (pos + 4)..<(pos + 8)).withUnsafeBytes { $0.load(as: UInt32.self).littleEndian }
            let bodyStart = pos + 8
            if cid == Data("fmt ".utf8), bodyStart + 12 <= data.count {
                byteRate = data.subdata(in: (bodyStart + 8)..<(bodyStart + 12)).withUnsafeBytes {
                    $0.load(as: UInt32.self).littleEndian
                }
            } else if cid == Data("data".utf8) {
                dataSize = csz
            }
            let padded = Int(csz) + (Int(csz) & 1)
            pos = bodyStart + padded
        }
        guard byteRate > 0, dataSize > 0 else { return nil }
        return Double(dataSize) / Double(byteRate)
    }

    /// Conservative upper bound for legitimate TTS duration of `text`.
    /// Exceeding this threshold catches generative TTS runaway / cross-lingual Chinese hallucinations
    /// (e.g., 25.6s returned for a 6-word English clause).
    public static func maxExpectedDurationSeconds(for text: String) -> Double {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return 2.0 }
        let words = trimmed.split(whereSeparator: \.isWhitespace).count
        let cjkCount = trimmed.unicodeScalars.filter {
            (0x4E00...0x9FFF).contains($0.value) ||
            (0x3040...0x30FF).contains($0.value) ||
            (0xAC00...0xD7AF).contains($0.value)
        }.count
        let latinUnits = max(Double(words), Double(max(0, trimmed.count - cjkCount)) / 5.5)
        let estimatedMax = latinUnits * 0.65 + Double(cjkCount) * 0.35 + 2.6
        return max(4.0, min(20.0, estimatedMax))
    }

    // MARK: - Helpers

    private static func post(path: String, apiKey: String, body: [String: Any], timeout: TimeInterval) async throws -> [String: Any] {
        let key = apiKey.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !key.isEmpty else { throw GeminiVoiceServiceError.missingAPIKey }

        var req = URLRequest(url: base.appendingPathComponent(path))
        req.httpMethod = "POST"
        req.setValue(key, forHTTPHeaderField: "x-goog-api-key")
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.timeoutInterval = timeout
        req.httpBody = try JSONSerialization.data(withJSONObject: body)

        let (data, resp) = try await URLSession.shared.data(for: req)
        let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(code) else {
            let rawErr = errorMessage(from: data)
            LiveSubLogger.log("MyVoice", "POST /\(path) HTTP \(code) raw: \(rawErr)")
            throw GeminiVoiceServiceError.server(code, rawErr)
        }
        guard let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
            throw GeminiVoiceServiceError.malformedResponse(String(decoding: data.prefix(200), as: UTF8.self))
        }
        return obj
    }

    static func errorMessage(from data: Data) -> String {
        if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let err = obj["error"] as? [String: Any],
           let msg = err["message"] as? String {
            return msg
        }
        return String(decoding: data.prefix(300), as: UTF8.self)
    }

    /// Finds the last `{ "type": "audio", "data": "<base64>" }` anywhere in the response,
    /// falling back to `output_audio.data`.
    static func findLastAudioData(in node: Any) -> String? {
        var found: String?
        func walk(_ n: Any) {
            if let dict = n as? [String: Any] {
                if (dict["type"] as? String) == "audio", let d = dict["data"] as? String, !d.isEmpty {
                    found = d
                }
                if let oa = dict["output_audio"] as? [String: Any] ?? dict["outputAudio"] as? [String: Any],
                   let d = oa["data"] as? String, !d.isEmpty, found == nil {
                    found = d
                }
                for (_, v) in dict { walk(v) }
            } else if let arr = n as? [Any] {
                for v in arr { walk(v) }
            }
        }
        walk(node)
        return found
    }
}
