import AVFoundation
import Foundation
import Testing
@testable import LiveSubCore

@Suite("LiveSubCore Verification Suite")
struct LiveSubCoreTests {

    @Test("Setup JSON includes Live Translate config, glossary, and session management")
    func testSetupJSONPayload() throws {
        let jsonStr = try GeminiLiveProtocol.makeSetupJSON(
            targetLanguageCode: TranslationLanguage.zhHans.rawValue,
            echoTargetLanguage: false,
            systemInstruction: "Keep Kubernetes untranslated.",
            resumptionHandle: "handle-abc-123",
            includeSessionManagement: true
        )

        let data = try #require(jsonStr.data(using: .utf8))
        let root = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        let setup = try #require(root["setup"] as? [String: Any])

        #expect(setup["model"] as? String == "models/gemini-3.5-live-translate-preview")
        #expect(setup["inputAudioTranscription"] != nil)
        #expect(setup["outputAudioTranscription"] != nil)
        #expect(setup["contextWindowCompression"] != nil)

        let resumption = try #require(setup["sessionResumption"] as? [String: Any])
        #expect(resumption["handle"] as? String == "handle-abc-123")

        let genConfig = try #require(setup["generationConfig"] as? [String: Any])
        let modalities = try #require(genConfig["responseModalities"] as? [String])
        #expect(modalities == ["AUDIO"])

        let transConfig = try #require(genConfig["translationConfig"] as? [String: Any])
        #expect(transConfig["targetLanguageCode"] as? String == "zh-Hans")
        #expect(transConfig["echoTargetLanguage"] as? Bool == false)
    }

    @Test("Minimal setup JSON omits session management when falling back")
    func testMinimalSetupJSON() throws {
        let jsonStr = try GeminiLiveProtocol.makeSetupJSON(
            targetLanguageCode: "en",
            echoTargetLanguage: true,
            systemInstruction: "",
            resumptionHandle: nil,
            includeSessionManagement: false
        )
        let data = try #require(jsonStr.data(using: .utf8))
        let root = try #require(JSONSerialization.jsonObject(with: data) as? [String: Any])
        let setup = try #require(root["setup"] as? [String: Any])

        #expect(setup["contextWindowCompression"] == nil)
        #expect(setup["sessionResumption"] == nil)
        #expect(setup["systemInstruction"] == nil)
    }

    @Test("Decode Gemini Live server messages (setupComplete, transcripts, resumption, GoAway)")
    func testDecodeServerMessages() throws {
        let transcriptJSON = """
        {
          "serverContent": {
            "inputTranscription": { "text": "Let's ship it tomorrow.", "languageCode": "en" },
            "outputTranscription": { "text": "我们明天发布吧。", "languageCode": "zh-Hans" },
            "turnComplete": true
          },
          "sessionResumptionUpdate": {
            "newHandle": "resume-token-99",
            "resumable": true
          }
        }
        """
        let decoded = try GeminiLiveProtocol.decodeServerMessage(from: Data(transcriptJSON.utf8))
        #expect(decoded.serverContent?.inputTranscription?.text == "Let's ship it tomorrow.")
        #expect(decoded.serverContent?.outputTranscription?.text == "我们明天发布吧。")
        #expect(decoded.serverContent?.turnComplete == true)
        #expect(decoded.sessionResumptionUpdate?.newHandle == "resume-token-99")
        #expect(decoded.sessionResumptionUpdate?.resumable == true)

        let goAwayJSON = #"{"goAway":{"timeLeft":"45s"}}"#
        let goAway = try GeminiLiveProtocol.decodeServerMessage(from: Data(goAwayJSON.utf8))
        #expect(goAway.goAway?.timeLeft == "45s")
    }

    @Test("PCM16kMonoResampler downsamples 48kHz stereo Float32 into 16kHz Int16 mono with L+R downmix")
    func testResampler48kStereoTo16kMono() throws {
        let srcFormat = try #require(AVAudioFormat(
            commonFormat: .pcmFormatFloat32,
            sampleRate: 48_000,
            channels: 2,
            interleaved: false
        ))
        // Stream 5 consecutive 100 ms buffers (0.5 s total) with signal on right channel only
        // to verify both continuous 16 kHz rate accuracy and stereo-to-mono downmixing.
        let resampler = PCM16kMonoResampler()
        var totalPCM = Data()

        for block in 0..<5 {
            let buffer = try #require(AVAudioPCMBuffer(pcmFormat: srcFormat, frameCapacity: 4_800))
            buffer.frameLength = 4_800
            if let ch0 = buffer.floatChannelData?[0], let ch1 = buffer.floatChannelData?[1] {
                for i in 0..<4_800 {
                    let sampleIndex = Double(block * 4_800 + i)
                    let sample = Float(sin(2.0 * Double.pi * 440.0 * sampleIndex / 48_000.0)) * 0.6
                    ch0[i] = 0.0
                    ch1[i] = sample
                }
            }
            if let chunk = resampler.convert(buffer: buffer) {
                totalPCM.append(chunk)
            }
        }

        // 0.5 s @ 16 kHz Int16 mono = 16,000 bytes (allowing small FIR priming delay on first block)
        #expect(totalPCM.count >= 15_000 && totalPCM.count <= 16_200)
        let db = AudioChunkGate.computeDecibels(pcm16Data: totalPCM)
        #expect(db > -20.0 && db < -3.0)
    }

    @Test("AudioChunkGate emits exact 3,200-byte chunks with pre-roll and silence gating")
    func testAudioChunkGatePreRollAndHangover() {
        let gate = AudioChunkGate(
            chunkBytes: 3_200,
            preRollCount: 2,
            hangoverChunks: 2,
            silenceGateEnabled: true,
            silenceThresholdDB: -40.0
        )

        let silenceChunk = Data(repeating: 0, count: 3_200)
        var loudSamples = [Int16](repeating: 0, count: 1_600)
        for i in 0..<1_600 {
            loudSamples[i] = Int16(sin(Double(i) * 0.2) * 12_000.0)
        }
        let speechChunk = loudSamples.withUnsafeBytes { Data($0) }

        // Push 3 silent chunks -> nothing sent, 2 stored in pre-roll ring
        let out1 = gate.push(pcm16kMono: silenceChunk + silenceChunk + silenceChunk)
        #expect(out1.chunksToSend.isEmpty)
        #expect(out1.isSpeaking == false)

        // Push 1 speech chunk -> flushes 2 pre-roll chunks + 1 speech chunk = 3 chunks
        let out2 = gate.push(pcm16kMono: speechChunk)
        #expect(out2.chunksToSend.count == 3)
        #expect(out2.chunksToSend.allSatisfy { $0.count == 3_200 })
        #expect(out2.isSpeaking == true)

        // Push 3 silent chunks -> 2 hangover chunks emitted, 3rd gated silent
        let out3 = gate.push(pcm16kMono: silenceChunk + silenceChunk + silenceChunk)
        #expect(out3.chunksToSend.count == 2)
        #expect(out3.isSpeaking == false)
    }

    @Test("TranscriptAccumulator merges fragments and exports Markdown / SRT cleanly")
    func testTranscriptAccumulatorAndExporters() {
        var acc = TranscriptAccumulator(maxMonologueLength: 140, pauseSplitInterval: 3.0)
        let t0 = Date(timeIntervalSince1970: 1_700_000_000)

        acc.appendInputTranscript(speaker: .remote, text: "Hello", languageCode: "en", targetLanguageCode: "zh-Hans", now: t0)
        acc.appendInputTranscript(speaker: .remote, text: "everyone,", languageCode: "en", targetLanguageCode: "zh-Hans", now: t0.addingTimeInterval(0.3))
        acc.appendOutputTranscript(speaker: .remote, text: "大家好", targetLanguageCode: "zh-Hans", now: t0.addingTimeInterval(0.4))
        acc.appendOutputTranscript(speaker: .remote, text: "，欢迎参会。", targetLanguageCode: "zh-Hans", now: t0.addingTimeInterval(0.6))
        acc.finalizeTurn(speaker: .remote)

        acc.appendInputTranscript(speaker: .local, text: "谢谢邀请。", languageCode: "zh-Hans", targetLanguageCode: "en", now: t0.addingTimeInterval(2.0))
        acc.appendOutputTranscript(speaker: .local, text: "Thanks for", targetLanguageCode: "en", now: t0.addingTimeInterval(2.2))
        acc.appendOutputTranscript(speaker: .local, text: "having me.", targetLanguageCode: "en", now: t0.addingTimeInterval(2.5))
        acc.finalizeTurn(speaker: .local)

        let segments = acc.allVisibleSegments
        #expect(segments.count == 2)
        #expect(segments[0].speaker == .remote)
        #expect(segments[0].originalText == "Hello everyone,")
        #expect(segments[0].translatedText == "大家好，欢迎参会。")
        #expect(segments[1].speaker == .local)
        #expect(segments[1].translatedText == "Thanks for having me.")

        let md = TranscriptExporter.toMarkdown(segments: segments)
        #expect(md.contains("大家好，欢迎参会。"))
        #expect(md.contains("Thanks for having me."))

        let srt = TranscriptExporter.toSRT(segments: segments)
        #expect(srt.contains("00:00:00,000 -->"))
        #expect(srt.contains("[对方] 大家好，欢迎参会。"))
    }

    @Test("RemoteSpeakerDiarizer distinguishes two distinct voices and re-identifies the first speaker")
    func testRemoteSpeakerDiarizerDistinguishesVoices() {
        let diarizer = RemoteSpeakerDiarizer(maxSpeakers: 6, similarityThreshold: 0.84)

        // Helper: synthesize 16 kHz voiced speech-like harmonic complex with distinct F0 & formant balance
        func makeVoiceChunks(f0: Double, harmonicRollOff: Double, formantBoostHz: Double, chunkCount: Int) -> [Data] {
            let sr = 16_000.0
            let chunkSamples = 1_600
            var chunks: [Data] = []
            for c in 0..<chunkCount {
                var samples = [Int16](repeating: 0, count: chunkSamples)
                for i in 0..<chunkSamples {
                    let t = Double(c * chunkSamples + i) / sr
                    var v = 0.0
                    var h = 1
                    while Double(h) * f0 < 6_000.0 {
                        let freq = Double(h) * f0
                        let formantGain = 1.0 / (1.0 + pow((freq - formantBoostHz) / 350.0, 2.0))
                        let amp = pow(Double(h), -harmonicRollOff) * (0.25 + 1.8 * formantGain)
                        v += amp * sin(2.0 * Double.pi * freq * t)
                        h += 1
                    }
                    samples[i] = Int16(max(-30_000.0, min(30_000.0, v * 9_000.0)))
                }
                chunks.append(samples.withUnsafeBytes { Data($0) })
            }
            return chunks
        }

        let voiceA = makeVoiceChunks(f0: 112.0, harmonicRollOff: 1.1, formantBoostHz: 650.0, chunkCount: 8)
        let voiceB = makeVoiceChunks(f0: 245.0, harmonicRollOff: 0.75, formantBoostHz: 1_950.0, chunkCount: 8)
        let silence = Data(repeating: 0, count: 3_200)

        var firstSpeaker: SpeakerAssignment?
        for chunk in voiceA {
            if let a = diarizer.processAudioChunk(chunk) { firstSpeaker = a }
        }
        #expect(firstSpeaker?.speakerID == "remote-1")

        // 0.6s pause between speakers
        for _ in 0..<6 { _ = diarizer.processAudioChunk(silence) }

        var secondSpeaker: SpeakerAssignment?
        for chunk in voiceB {
            if let a = diarizer.processAudioChunk(chunk) { secondSpeaker = a }
        }
        #expect(secondSpeaker?.speakerID == "remote-2")
        #expect(secondSpeaker?.didSwitchSpeaker == true)

        // 0.6s pause, then Voice A returns -> should map back to remote-1
        for _ in 0..<6 { _ = diarizer.processAudioChunk(silence) }

        var returnedSpeaker: SpeakerAssignment?
        for chunk in voiceA {
            if let a = diarizer.processAudioChunk(chunk) { returnedSpeaker = a }
        }
        #expect(returnedSpeaker?.speakerID == "remote-1")
    }

    @Test("Speaker renaming retroactively updates history and preserves speaker IDs")
    func testSpeakerRenaming() {
        var acc = TranscriptAccumulator()
        acc.appendInputTranscript(
            speaker: .remote,
            speakerID: "remote-1",
            speakerLabel: "对方 1",
            speakerColorIndex: 0,
            text: "Hi team",
            languageCode: "en",
            targetLanguageCode: "zh-Hans"
        )
        acc.appendOutputTranscript(
            speaker: .remote,
            speakerID: "remote-1",
            speakerLabel: "对方 1",
            speakerColorIndex: 0,
            text: "大家好",
            targetLanguageCode: "zh-Hans"
        )
        acc.finalizeTurn(speaker: .remote)

        acc.renameSpeaker(speakerID: "remote-1", newName: "Alex")
        let all = acc.allVisibleSegments
        #expect(all.count == 1)
        #expect(all[0].speakerLabel == "Alex")
        #expect(TranscriptExporter.toMarkdown(segments: all).contains("**Alex**"))
    }

    @Test("LocalTTSCatalog discovers macOS output devices, English voices, and backwards-compatible TTS config")
    func testLocalTTSCatalogAndConfig() throws {
        let voices = LocalTTSCatalog.systemEnglishVoices()
        #expect(!voices.isEmpty)

        let outputs = LocalTTSCatalog.outputDevices()
        #expect(!outputs.isEmpty)

        let inputs = LocalTTSCatalog.inputDevices()
        #expect(!inputs.isEmpty)

        // Ensure v1 saved config JSON (without new TTS or input device fields) still decodes with sane defaults
        let legacyJSON = #"{"remoteEnabled":true,"localEnabled":true,"remoteTargetLanguage":"zh-Hans","localTargetLanguage":"en","echoTargetLanguage":false,"playTranslatedAudio":false,"translatedAudioVolume":0.65,"glossaryPrompt":"","silenceGateEnabled":true,"silenceThresholdDB":-48,"captureTarget":{"allSystemAudio":{}},"displayMode":"bilingualTranslationFirst","fontSize":18,"hudOpacity":0.84,"maxVisibleSegments":3,"hudLocked":false}"#
        let decoded = try JSONDecoder().decode(LiveSubConfiguration.self, from: Data(legacyJSON.utf8))
        #expect(decoded.localTTSEngine == .geminiNative)
        #expect(decoded.localTTSDuplexMode == .fullDuplexSmart)
        #expect(decoded.enableRemoteDiarization == true)
        #expect(decoded.localInputDeviceUID == "")

        // Round-trip AudioCaptureTarget.audioInputDevice
        var custom = LiveSubConfiguration()
        custom.captureTarget = .audioInputDevice(uid: "dev-uid-1", name: "USB Audio Interface")
        custom.localInputDeviceUID = "mic-uid-2"
        let reEncoded = try JSONEncoder().encode(custom)
        let reDecoded = try JSONDecoder().decode(LiveSubConfiguration.self, from: reEncoded)
        #expect(reDecoded.captureTarget == .audioInputDevice(uid: "dev-uid-1", name: "USB Audio Interface"))
        #expect(reDecoded.localInputDeviceUID == "mic-uid-2")
    }

    @Test("PCM24kStreamPlayer jitter-buffers and cleanly resets activity state on flush/stop")
    func testPCMPlayerLifecycleAndReset() {
        final class FlagBox: @unchecked Sendable {
            private let lock = NSLock()
            var states: [Bool] = []
            func append(_ v: Bool) { lock.withLock { states.append(v) } }
            var last: Bool? { lock.withLock { states.last } }
        }
        let box = FlagBox()
        let player = PCM24kStreamPlayer(prebufferMs: 260, coalesceMs: 120) { active in
            box.append(active)
        }
        player.setEnabled(false, volume: 0.5)
        player.enqueuePCM24kInt16(Data(repeating: 0, count: 4_800))
        #expect(player.isActivelyPlaying == false)
        player.flushStreamTail()
        player.stop()
        #expect(player.isActivelyPlaying == false)
        #expect(box.last != true)
    }

    @Test("AudioSampleRingBuffer streams continuously across wrap-around without mid-stream stalls")
    func testAudioSampleRingBufferContinuousStreaming() {
        let ring = AudioSampleRingBuffer(capacitySamples: 8_000, prebufferSamples: 1_000)
        // Push 600 samples (< prebuffer) -> should stay silent until primed
        ring.write(samples: [Float](repeating: 0.5, count: 600))
        var out = [Float](repeating: 0, count: 512)
        let r1 = out.withUnsafeMutableBufferPointer { ring.read(into: $0.baseAddress!, frameCount: 512, volume: 1.0) }
        #expect(r1.hasAudio == false)
        #expect(ring.availableSamples == 600)

        // Push 600 more (total 1200 >= 1000) -> primed and streams continuously!
        ring.write(samples: [Float](repeating: 0.5, count: 600))
        let r2 = out.withUnsafeMutableBufferPointer { ring.read(into: $0.baseAddress!, frameCount: 512, volume: 1.0) }
        #expect(r2.hasAudio == true)
        #expect(r2.drainedNow == false)
        #expect(ring.availableSamples == 688)

        // Push smaller 200-sample increment -> STILL streams continuously without re-priming!
        ring.write(samples: [Float](repeating: 0.5, count: 200))
        let r3 = out.withUnsafeMutableBufferPointer { ring.read(into: $0.baseAddress!, frameCount: 512, volume: 1.0) }
        #expect(r3.hasAudio == true)
        #expect(r3.drainedNow == false)
        #expect(ring.availableSamples == 376)

        // Final drain smoothly marks drainedNow = true
        let r4 = out.withUnsafeMutableBufferPointer { ring.read(into: $0.baseAddress!, frameCount: 512, volume: 1.0) }
        #expect(r4.hasAudio == true)
        #expect(r4.drainedNow == true)
        #expect(ring.availableSamples == 0)
    }

    @Test("EchoLoopGuard blocks English speaker echo while letting Chinese speech pass freely")
    func testEchoLoopGuard() {
        let guarder = EchoLoopGuard(windowSeconds: 10.0)
        let t0 = Date(timeIntervalSince1970: 1_700_000_000)

        guarder.recordSpokenTTS("Hello everyone, let us review the timeline for next week.", now: t0)

        // Speaker echo of English phrase picked up 1.5s later -> BLOCKED
        let blockedEcho = guarder.isLikelySelfEcho(
            inputText: "review the timeline for next week",
            detectedLanguageCode: "en",
            targetLanguageCode: "en",
            echoTargetLanguage: false,
            isTTSRecentlyActive: true,
            now: t0.addingTimeInterval(1.5)
        )
        #expect(blockedEcho == true)

        // Genuine Chinese speech spoken AT THE EXACT SAME TIME while TTS plays -> ALLOWED!
        let allowedChinese = guarder.isLikelySelfEcho(
            inputText: "我们顺便把下周二的上线计划确认一下",
            detectedLanguageCode: "zh",
            targetLanguageCode: "en",
            echoTargetLanguage: false,
            isTTSRecentlyActive: true,
            now: t0.addingTimeInterval(1.5)
        )
        #expect(allowedChinese == false)

        // 2-letter misheard room echo like "Da." while TTS is active -> BLOCKED!
        let blockedShortDa = guarder.isLikelySelfEcho(
            inputText: "Da.",
            detectedLanguageCode: "ru",
            targetLanguageCode: "en",
            echoTargetLanguage: false,
            isTTSRecentlyActive: true,
            now: t0.addingTimeInterval(1.8)
        )
        #expect(blockedShortDa == true)

        // Autoregressive repetition loop ("Yes. Yes. Yes." / "Da. Da. Da.") -> DETECTED!
        #expect(guarder.recordAndDetectRepetitionLoop("Yes.", now: t0) == false)
        #expect(guarder.recordAndDetectRepetitionLoop("Yes.", now: t0.addingTimeInterval(0.4)) == false)
        #expect(guarder.recordAndDetectRepetitionLoop("Yes.", now: t0.addingTimeInterval(0.8)) == true)
    }

    @Test("EchoLoopGuard catches speaker echo re-transcribed as the same Chinese sentence")
    func testRepeatedUtteranceEcho() {
        let guarder = EchoLoopGuard()
        let t0 = Date(timeIntervalSince1970: 1_700_000_000)
        // User genuinely says this (simplified)
        #expect(guarder.detectRepeatedUtteranceEcho("我想介绍一下我的网站内容。", secondsSinceAudible: .infinity, now: t0) == false)
        // 3 s later, mic re-hears TTS (audible now), ASR outputs Traditional variant -> blocked
        #expect(guarder.detectRepeatedUtteranceEcho("想介紹一下", secondsSinceAudible: 0.2, now: t0.addingTimeInterval(3)) == true)
        #expect(guarder.detectRepeatedUtteranceEcho("我的網站內容。", secondsSinceAudible: 0.3, now: t0.addingTimeInterval(4)) == true)
        // A genuinely new sentence passes
        #expect(guarder.detectRepeatedUtteranceEcho("明天下午三点开会", secondsSinceAudible: 0.2, now: t0.addingTimeInterval(6)) == false)
        // Short genuine fragment ("我的网") while speaker quiet is never dropped
        #expect(guarder.detectRepeatedUtteranceEcho("我的网", secondsSinceAudible: 5, now: t0.addingTimeInterval(9)) == false)
    }

    @Test("GeminiVoiceService parses interaction audio and My Voice config round-trips")
    func testVoiceServiceParsingAndConfig() throws {
        let response: [String: Any] = [
            "steps": [
                ["type": "user_input", "content": [["type": "text", "text": "hi"]]],
                ["type": "model_output", "content": [["type": "audio", "data": "QUJD"], ["type": "audio", "data": "UklGRg=="]]]
            ]
        ]
        #expect(GeminiVoiceService.findLastAudioData(in: response) == "UklGRg==")
        #expect(GeminiVoiceService.findLastAudioData(in: ["output_audio": ["data": "WFla"]]) == "WFla")

        var cfg = LiveSubConfiguration()
        cfg.localTTSEngine = .geminiMyVoice
        cfg.myVoiceID = "voice_abc123"
        cfg.myVoiceName = "Ivan"
        let back = try JSONDecoder().decode(LiveSubConfiguration.self, from: JSONEncoder().encode(cfg))
        #expect(back.localTTSEngine == .geminiMyVoice)
        #expect(back.myVoiceID == "voice_abc123")
        #expect(back.myVoiceName == "Ivan")
    }

    @Test("EchoBargeInGate: holds TTS while user talks, silences echo, allows barge-in")
    func testEchoBargeInGate() {
        let gate = EchoBargeInGate(echoTailSeconds: 0.6, userHoldSeconds: 0.7, userSpeechDB: -45)
        gate.setMode(.smartTurnTaking)
        let chunk = Data(repeating: 1, count: 3_200)
        var t: TimeInterval = 100

        // User speaks while speaker is quiet -> pass + request playback hold
        let a = gate.process(chunk: chunk, chunkDB: -25, secondsSinceAudible: .infinity, now: t)
        #expect(a.toSend.first == chunk)
        #expect(a.holdPlaybackSeconds != nil)

        // User pauses > hold; TTS now playing; echo-level chunks -> silenced
        t += 1.5
        for i in 0..<5 {
            let e = gate.process(chunk: chunk, chunkDB: -40, secondsSinceAudible: 0.05, now: t + Double(i) * 0.1)
            #expect(e.suppressedEcho == true)
            #expect(e.toSend.first != chunk)
        }

        // User talks loudly over playback (>= envelope + 10 dB) for 2 chunks -> barge-in with pre-roll
        t += 0.6
        let b1 = gate.process(chunk: chunk, chunkDB: -22, secondsSinceAudible: 0.05, now: t)
        #expect(b1.didBargeIn == false)
        let b2 = gate.process(chunk: chunk, chunkDB: -21, secondsSinceAudible: 0.05, now: t + 0.1)
        #expect(b2.didBargeIn == true)
        #expect(b2.holdPlaybackSeconds != nil)
        #expect(b2.toSend.count >= 2)

        // Pure full duplex passes everything
        gate.setMode(.pureFullDuplex)
        let p = gate.process(chunk: chunk, chunkDB: -40, secondsSinceAudible: 0.05, now: t + 1)
        #expect(p.toSend.first == chunk)
    }

    @Test("VoiceSampleRecorder resamples 48kHz stereo input into a valid 24kHz mono 16-bit WAV file")
    func testVoiceSampleRecorderWAVConversion() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("livesub-vsr-\(UUID().uuidString).wav")
        defer { try? FileManager.default.removeItem(at: tmp) }

        let srcFormat = try #require(AVAudioFormat(
            commonFormat: .pcmFormatFloat32,
            sampleRate: 48_000,
            channels: 2,
            interleaved: false
        ))
        let converter = try #require(AVAudioConverter(from: srcFormat, to: VoiceSampleRecorder.targetFormat))
        converter.downmix = true

        do {
            let outFile = try AVAudioFile(
                forWriting: tmp,
                settings: VoiceSampleRecorder.wavSettings,
                commonFormat: .pcmFormatInt16,
                interleaved: true
            )
            // Feed 0.5 s (5 x 4800 frames @ 48 kHz) of 440 Hz tone
            var totalWritten: AVAudioFrameCount = 0
            var peakLevel: Float = 0
            for block in 0..<5 {
                let buf = try #require(AVAudioPCMBuffer(pcmFormat: srcFormat, frameCapacity: 4_800))
                buf.frameLength = 4_800
                if let ch0 = buf.floatChannelData?[0], let ch1 = buf.floatChannelData?[1] {
                    for i in 0..<4_800 {
                        let s = Float(sin(2.0 * Double.pi * 440.0 * Double(block * 4_800 + i) / 48_000.0)) * 0.5
                        ch0[i] = s
                        ch1[i] = s
                    }
                }
                let res = try VoiceSampleRecorder.convertAndWrite(buffer: buf, converter: converter, to: outFile)
                totalWritten += res.framesWritten
                peakLevel = max(peakLevel, res.normalizedLevel)
            }
            #expect(totalWritten >= 11_000 && totalWritten <= 12_500)
            #expect(peakLevel > 0.3)
        }

        // Re-open the closed WAV file and verify exact 24 kHz mono 16-bit header + duration
        let reader = try AVAudioFile(forReading: tmp)
        #expect(reader.fileFormat.sampleRate == 24_000)
        #expect(reader.fileFormat.channelCount == 1)
        let duration = Double(reader.length) / reader.fileFormat.sampleRate
        #expect(duration >= 0.45 && duration <= 0.52)

        let raw = try Data(contentsOf: tmp)
        #expect(raw.prefix(4) == Data("RIFF".utf8))
    }

    @Test("GeminiVoiceService.prepareWAVForUpload normalizes quiet WAV and trims dead air cleanly")
    func testPrepareWAVForUpload() throws {
        let tmp = FileManager.default.temporaryDirectory
            .appendingPathComponent("livesub-quiet-\(UUID().uuidString).wav")
        defer { try? FileManager.default.removeItem(at: tmp) }

        let fmt = VoiceSampleRecorder.targetFormat
        let totalFrames = 24_000 * 4 // 4 s: 1s silence + 2s quiet tone (peak ~5000) + 1s silence
        let buf = try #require(AVAudioPCMBuffer(pcmFormat: fmt, frameCapacity: AVAudioFrameCount(totalFrames)))
        buf.frameLength = AVAudioFrameCount(totalFrames)
        let ptr = try #require(buf.int16ChannelData?[0])
        for i in 0..<totalFrames {
            if i >= 24_000 && i < 72_000 {
                ptr[i] = Int16(sin(2.0 * Double.pi * 440.0 * Double(i) / 24_000.0) * 5_000.0)
            } else {
                ptr[i] = 0
            }
        }
        do {
            let f = try AVAudioFile(
                forWriting: tmp,
                settings: VoiceSampleRecorder.wavSettings,
                commonFormat: .pcmFormatInt16,
                interleaved: true
            )
            try f.write(from: buf)
        }

        let quietData = try Data(contentsOf: tmp)
        let prepared = GeminiVoiceService.prepareWAVForUpload(quietData, trimSilence: true)
        #expect(prepared.prefix(4) == Data("RIFF".utf8))
        // Verify canonical 44-byte WAV header: "fmt " at offset 12 and "data" at offset 36 (no JUNK/FLLR chunks)
        #expect(prepared.subdata(in: 12..<16) == Data("fmt ".utf8))
        #expect(prepared.subdata(in: 36..<40) == Data("data".utf8))

        let outURL = FileManager.default.temporaryDirectory
            .appendingPathComponent("livesub-norm-check-\(UUID().uuidString).wav")
        defer { try? FileManager.default.removeItem(at: outURL) }
        try prepared.write(to: outURL)

        let reader = try AVAudioFile(
            forReading: outURL,
            commonFormat: .pcmFormatInt16,
            interleaved: true
        )
        let dur = Double(reader.length) / reader.fileFormat.sampleRate
        // 2s tone + 0.2s lead + 0.25s tail = ~2.45s (trimmed from 4.0s)
        #expect(dur >= 2.2 && dur <= 2.8)

        let readBuf = try #require(AVAudioPCMBuffer(pcmFormat: reader.processingFormat, frameCapacity: AVAudioFrameCount(reader.length)))
        try reader.read(into: readBuf)
        let rptr = try #require(readBuf.int16ChannelData?[0])
        var peak: Int32 = 0
        for i in 0..<Int(readBuf.frameLength) {
            peak = max(peak, abs(Int32(rptr[i])))
        }
        // Boosted from 5,000 by max 5x -> ~25,000 without clipping
        #expect(peak >= 22_000 && peak <= 32_767)
    }

    @Test("TTS clause sanitizer strips fillers/trailing commas and duration guard flags runaway hallucinations")
    func testTTSSanitizerAndHallucinationGuard() {
        #expect(LocalEnglishTTSEngine.sanitizeClauseForTTS("uh,") == nil)
        #expect(LocalEnglishTTSEngine.sanitizeClauseForTTS("  um  ") == nil)
        #expect(
            LocalEnglishTTSEngine.sanitizeClauseForTTS(", and also uh dimension image, Xianlu Lipu,")
                == "and also dimension image, Xianlu Lipu."
        )
        #expect(
            LocalEnglishTTSEngine.sanitizeClauseForTTS("We launched the Lynk & Co 06 campaign!")
                == "We launched the Lynk & Co 06 campaign!"
        )

        // 6-word English clause -> max ~6.5s; a 25.6s Chinese hallucination WAV is caught cleanly
        let clause = "and also dimension image, Xianlu Lipu."
        let maxDur = GeminiVoiceService.maxExpectedDurationSeconds(for: clause)
        #expect(maxDur >= 5.0 && maxDur <= 8.0)

        let normalWAV = GeminiVoiceService.encodeCanonicalWAV(samples: [Int16](repeating: 0, count: 24_000 * 3))
        let runawayWAV = GeminiVoiceService.encodeCanonicalWAV(samples: [Int16](repeating: 0, count: 24_000 * 25))
        let normalDur = GeminiVoiceService.wavDurationSeconds(normalWAV) ?? 0
        let runawayDur = GeminiVoiceService.wavDurationSeconds(runawayWAV) ?? 0
        #expect(normalDur > 2.9 && normalDur < 3.1 && normalDur <= maxDur)
        #expect(runawayDur > 24.9 && runawayDur > maxDur)
    }

    @Test("QwenLiveTranslateProtocol builds regional URLs, voice-clone session updates, and parses server events")
    func testQwenLiveTranslateProtocol() throws {
        var cfg = LiveSubConfiguration()
        cfg.qwenRegion = "cn-beijing"
        cfg.qwenModel = "qwen3.8-livetranslate-flash-realtime"
        #expect(QwenLiveTranslateProtocol.webSocketURL(config: cfg)?.absoluteString
            == "wss://dashscope.aliyuncs.com/api-ws/v1/realtime?model=qwen3.8-livetranslate-flash-realtime")

        cfg.qwenRegion = "ap-southeast-1"
        #expect(QwenLiveTranslateProtocol.webSocketURL(config: cfg)?.absoluteString
            == "wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime?model=qwen3.8-livetranslate-flash-realtime")

        cfg.qwenWorkspaceID = "ws-abc123"
        #expect(QwenLiveTranslateProtocol.webSocketURL(config: cfg)?.absoluteString
            == "wss://ws-abc123.ap-southeast-1.maas.aliyuncs.com/api-ws/v1/realtime?model=qwen3.8-livetranslate-flash-realtime")

        let updateJSON = try QwenLiveTranslateProtocol.makeSessionUpdateJSON(
            targetLanguage: .en,
            wantAudio: true,
            voiceCloneMode: "once",
            fallbackVoice: "Cherry",
            glossaryPrompt: "Keep Kubernetes untranslated."
        )
        let root = try #require(JSONSerialization.jsonObject(with: Data(updateJSON.utf8)) as? [String: Any])
        #expect(root["type"] as? String == "session.update")
        let session = try #require(root["session"] as? [String: Any])
        #expect(session["enable_voice_clone"] as? Bool == true)
        #expect(session["voice"] as? String == "default")
        #expect(session["instructions"] as? String == "Keep Kubernetes untranslated.")
        let transOpts = try #require(session["translation_options"] as? [String: Any])
        #expect(transOpts["target_language"] as? String == "en")

        let textOnlyJSON = try QwenLiveTranslateProtocol.makeSessionUpdateJSON(
            targetLanguage: .zhHans,
            wantAudio: false,
            voiceCloneMode: "never",
            fallbackVoice: "Cherry"
        )
        let root2 = try #require(JSONSerialization.jsonObject(with: Data(textOnlyJSON.utf8)) as? [String: Any])
        let session2 = try #require(root2["session"] as? [String: Any])
        #expect(session2["enable_voice_clone"] as? Bool == false)
        #expect(session2["voice"] as? String == "Cherry")

        let outEvt = QwenLiveTranslateProtocol.parseServerEvent(
            from: Data(#"{"type":"response.audio_transcript.delta","delta":"Hello world"}"#.utf8)
        )
        #expect(outEvt.count == 1)
        if case .outputTranscript(let text, _) = outEvt[0] {
            #expect(text == "Hello world")
        } else {
            Issue.record("Expected outputTranscript event")
        }
    }

    @Test("OpenAIRealtimeProtocol builds translate vs general session updates, upsamples 16k->24k, and parses custom headers")
    func testOpenAIRealtimeProtocol() throws {
        let url = OpenAIRealtimeProtocol.webSocketURL(
            baseURL: "wss://api.openai.com/v1/realtime",
            model: "gpt-realtime-translate"
        )
        #expect(url?.absoluteString == "wss://api.openai.com/v1/realtime?model=gpt-realtime-translate")

        let translateJSON = try OpenAIRealtimeProtocol.makeSessionUpdateJSON(
            model: "gpt-realtime-translate",
            targetLanguage: .zhHans,
            wantAudio: true,
            voice: "coral",
            systemInstruction: "Keep API names."
        )
        let root = try #require(JSONSerialization.jsonObject(with: Data(translateJSON.utf8)) as? [String: Any])
        let session = try #require(root["session"] as? [String: Any])
        let audio = try #require(session["audio"] as? [String: Any])
        let output = try #require(audio["output"] as? [String: Any])
        #expect(output["language"] as? String == "zh")
        #expect(output["voice"] as? String == "coral")

        let generalJSON = try OpenAIRealtimeProtocol.makeSessionUpdateJSON(
            model: "gpt-realtime-2",
            targetLanguage: .en,
            wantAudio: false,
            voice: "alloy",
            systemInstruction: ""
        )
        let root2 = try #require(JSONSerialization.jsonObject(with: Data(generalJSON.utf8)) as? [String: Any])
        let session2 = try #require(root2["session"] as? [String: Any])
        #expect(session2["modalities"] as? [String] == ["text"])

        // 1600 Int16 samples @ 16 kHz (100 ms = 3200 bytes) -> 2400 Int16 samples @ 24 kHz (4800 bytes)
        let pcm16k = Data(count: 3200)
        let pcm24k = OpenAIRealtimeProtocol.upsample16kTo24kInt16(pcm16k)
        #expect(pcm24k.count == 4800)

        let headers = OpenAIRealtimeProtocol.parseExtraHeadersJSON(#"{"xi-api-key":"abc123","X-Test":"1"}"#)
        #expect(headers["xi-api-key"] == "abc123")
        #expect(headers["X-Test"] == "1")
    }

    @Test("DoubaoASTProtocol encodes protobuf requests and decodes framed & unframed server responses")
    func testDoubaoASTProtocol() {
        let startPB = DoubaoASTProtocol.buildStartSessionPayload(
            sessionID: "sess-1",
            targetLanguage: .en,
            mode: "s2s"
        )
        let parsedStart = DoubaoASTProtocol.parseServerFrame(startPB)
        #expect(parsedStart.eventID == DoubaoASTProtocol.evtStartSession)

        // Construct a synthetic server translation subtitle response (field 2 = 654, field 5 = "Hello Doubao")
        var proto = Data([0x10, 0x8E, 0x05]) // field 2 varint 654 (0x28E -> 0x8E 0x05)
        let textBytes = Data("Hello Doubao".utf8)
        proto.append(contentsOf: [0x2A, UInt8(textBytes.count)]) // field 5 bytes
        proto.append(textBytes)

        let unframed = DoubaoASTProtocol.parseServerFrame(proto)
        #expect(unframed.eventID == DoubaoASTProtocol.evtTranslationSubtitleResponse)
        #expect(unframed.text == "Hello Doubao")

        let framed = DoubaoASTProtocol.packFrame(payload: proto)
        let parsedFramed = DoubaoASTProtocol.parseServerFrame(framed)
        #expect(parsedFramed.eventID == DoubaoASTProtocol.evtTranslationSubtitleResponse)
        #expect(parsedFramed.text == "Hello Doubao")
    }

    @Test("LiveSubConfiguration backwards-compatibly decodes legacy v1.0 JSON and factory creates all 5 providers")
    func testMultiProviderConfigAndFactory() throws {
        let legacyJSON = #"{"remoteEnabled":true,"localEnabled":true,"remoteTargetLanguage":"zh-Hans","localTargetLanguage":"en"}"#
        let decoded = try JSONDecoder().decode(LiveSubConfiguration.self, from: Data(legacyJSON.utf8))
        #expect(decoded.provider == .gemini)
        #expect(decoded.qwenModel == "qwen3.8-livetranslate-flash-realtime")
        #expect(decoded.qwenRegion == "cn-beijing")
        #expect(decoded.doubaoResourceID == "volc.service_type.10053")

        var creds = ProviderCredentials()
        #expect(!creds.hasCredentials(for: .qwen, config: decoded))
        creds.qwenAPIKey = "sk-test"
        #expect(creds.hasCredentials(for: .qwen, config: decoded))
        #expect(!creds.hasCredentials(for: .doubao, config: decoded))
        creds.doubaoAppKey = "app"
        creds.doubaoAccessKey = "acc"
        #expect(creds.hasCredentials(for: .doubao, config: decoded))

        for provider in TranslationProviderID.allCases {
            let client = RealtimeTranslateProviderFactory.makeClient(provider: provider, track: .remote) { _ in }
            client.disconnect()
        }
    }
}
