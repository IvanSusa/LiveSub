"""Unit test suite for LiveSub-Windows core DSP, echo guards, transcript exporter,
and all 5 pluggable provider protocol codecs (Gemini, Qwen, OpenAI, Doubao, Custom).
Runs cleanly on both macOS and Windows without requiring live API keys or WASAPI hardware.
"""

from __future__ import annotations

import base64
import json
import math
import struct
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from livesub.audio.meeting_virtual_mic import MeetingVirtualMicManager
from livesub.audio.wasapi_engine import detect_virtual_cable_outputs, is_likely_headphones
from livesub.core.audio_dsp import (
    AudioChunkGate,
    AudioSampleRingBuffer,
    compute_decibels,
    encode_canonical_wav,
    inspect_wav_quality,
    parse_wav_pcm,
    prepare_wav_for_voice_upload,
    resample_pcm16_to_mono,
    wav_duration_seconds,
)
from livesub.core.echo_guards import (
    EchoBargeInGate,
    EchoLoopGuard,
    max_expected_tts_duration_seconds,
    sanitize_clause_for_tts,
)
from livesub.core.models import (
    AudioDeviceInfo,
    ConfigStore,
    DuplexMode,
    LiveSubConfig,
    ProviderID,
    SpeakerTrack,
    VoiceCloneProviderID,
    extract_clean_model_id,
    get_default_recommended_model,
    get_language,
    get_recommended_models,
)
from livesub.core.transcript import TranscriptAccumulator, TranscriptExporter
from livesub.providers import (
    ProviderRegistry,
    QwenVoiceCloneService,
    derive_models_http_url,
    merge_fetched_models,
)
from livesub.providers.doubao_provider import DoubaoASTProtocol
from livesub.providers.gemini_provider import GeminiLiveProtocol, GeminiVoiceService
from livesub.providers.openai_provider import CustomRealtimeProvider, OpenAIRealtimeProtocol
from livesub.providers.qwen_provider import QwenLiveTranslateProtocol


def _make_sine_pcm16(freq_hz: float, duration_sec: float, rate: int = 16_000, amp: float = 0.5, channels: int = 1) -> bytes:
    n = int(rate * duration_sec)
    t = np.arange(n, dtype=np.float32) / float(rate)
    mono = (np.sin(2.0 * math.pi * freq_hz * t) * (32767.0 * amp)).astype(np.int16)
    if channels == 1:
        return mono.tobytes()
    stereo = np.zeros((n, channels), dtype=np.int16)
    stereo[:, 1] = mono  # signal only on right channel to verify L+R downmix
    return stereo.reshape(-1).tobytes()


class LiveSubCoreTestSuite(unittest.TestCase):
    def test_provider_registry_contains_all_five_providers(self) -> None:
        metas = ProviderRegistry.all_metadata()
        ids = {m.provider_id for m in metas}
        self.assertEqual(
            ids,
            {
                ProviderID.GEMINI,
                ProviderID.QWEN,
                ProviderID.OPENAI,
                ProviderID.DOUBAO,
                ProviderID.CUSTOM_REALTIME,
            },
        )

    def test_config_roundtrip_and_unknown_field_tolerance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            store = ConfigStore(path)
            cfg = LiveSubConfig(
                provider=ProviderID.QWEN.value,
                qwen_api_key="sk-test-qwen",
                qwen_voice_clone_mode="always",
                gemini_api_key="AIzaTest",
                my_voice_id="voice_xyz",
                hud_geometry=[100, 200, 900, 260],
            )
            store.save(cfg)
            # Inject an unknown future key to confirm backwards/forwards tolerance
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw["future_unrecognized_field"] = 123
            path.write_text(json.dumps(raw), encoding="utf-8")

            loaded = store.load()
            self.assertEqual(loaded.provider, ProviderID.QWEN.value)
            self.assertEqual(loaded.qwen_api_key, "sk-test-qwen")
            self.assertEqual(loaded.qwen_voice_clone_mode, "always")
            self.assertEqual(loaded.my_voice_id, "voice_xyz")
            self.assertEqual(loaded.hud_geometry, [100, 200, 900, 260])

    def test_resample_48k_stereo_to_16k_mono_with_downmix(self) -> None:
        stereo_48k = _make_sine_pcm16(440.0, 0.5, rate=48_000, amp=0.6, channels=2)
        mono_16k = resample_pcm16_to_mono(stereo_48k, src_rate=48_000, src_channels=2, dst_rate=16_000)
        self.assertAlmostEqual(len(mono_16k), 16_000, delta=64)
        db = compute_decibels(mono_16k)
        self.assertGreater(db, -20.0)
        self.assertLess(db, -3.0)

    def test_audio_chunk_gate_preroll_and_hangover(self) -> None:
        gate = AudioChunkGate(
            chunk_bytes=3_200,
            pre_roll_count=2,
            hangover_chunks=2,
            silence_gate_enabled=True,
            silence_threshold_db=-40.0,
        )
        silence = bytes(3_200)
        speech = _make_sine_pcm16(300.0, 0.1, rate=16_000, amp=0.4)
        self.assertEqual(len(speech), 3_200)

        out1 = gate.push(silence * 3)
        self.assertEqual(len(out1.chunks_to_send), 0)
        self.assertFalse(out1.is_speaking)

        out2 = gate.push(speech)
        self.assertEqual(len(out2.chunks_to_send), 3)  # 2 pre-roll + 1 speech
        self.assertTrue(out2.is_speaking)

        out3 = gate.push(silence * 3)
        self.assertEqual(len(out3.chunks_to_send), 2)  # 2 hangover, 3rd gated
        self.assertFalse(out3.is_speaking)

    def test_ring_buffer_continuous_streaming_and_catchup(self) -> None:
        ring = AudioSampleRingBuffer(capacity_samples=24_000 * 10, prebuffer_samples=1_000, sample_rate=24_000)
        ring.write(np.full(600, 0.5, dtype=np.float32))
        _, has_audio, _ = ring.read(512)
        self.assertFalse(has_audio)

        ring.write(np.full(600, 0.5, dtype=np.float32))
        _, has_audio2, drained2 = ring.read(512)
        self.assertTrue(has_audio2)
        self.assertFalse(drained2)
        self.assertEqual(ring.available_samples, 688)

        # Push 7s backlog -> catch-up rate should engage at 1.30x
        ring.write(np.full(24_000 * 7, 0.25, dtype=np.float32))
        self.assertGreaterEqual(ring.recommended_catchup_rate(), 1.25)

    def test_canonical_wav_and_gain_normalization(self) -> None:
        # 4s quiet clip: 1s silence + 2s quiet tone (~5000 peak) + 1s silence
        quiet_tone = _make_sine_pcm16(440.0, 2.0, rate=24_000, amp=5_000.0 / 32767.0)
        silence_1s = bytes(24_000 * 2)
        raw_wav = encode_canonical_wav(silence_1s + quiet_tone + silence_1s, sample_rate=24_000)
        self.assertEqual(raw_wav[:4], b"RIFF")
        self.assertEqual(raw_wav[12:16], b"fmt ")
        self.assertEqual(raw_wav[36:40], b"data")

        prepared = prepare_wav_for_voice_upload(raw_wav, trim_silence=True)
        self.assertEqual(prepared[12:16], b"fmt ")
        self.assertEqual(prepared[36:40], b"data")

        dur = wav_duration_seconds(prepared)
        self.assertIsNotNone(dur)
        assert dur is not None
        self.assertGreaterEqual(dur, 2.2)
        self.assertLessEqual(dur, 2.8)

        parsed = parse_wav_pcm(prepared)
        assert parsed is not None
        pcm, sr, ch, bits = parsed
        self.assertEqual((sr, ch, bits), (24_000, 1, 16))
        peak = int(np.max(np.abs(np.frombuffer(pcm, dtype=np.int16))))
        self.assertGreaterEqual(peak, 22_000)
        self.assertLessEqual(peak, 32_767)

    def test_echo_barge_in_gate_and_loop_guard(self) -> None:
        gate = EchoBargeInGate(echo_tail_seconds=0.6, user_hold_seconds=0.7, user_speech_db=-45.0)
        gate.set_mode(DuplexMode.SMART_TURN_TAKING)
        chunk = bytes([1] * 3_200)
        t = 100.0

        res = gate.process(chunk, chunk_db=-25.0, seconds_since_audible=float("inf"), now=t)
        self.assertEqual(res.to_send[0], chunk)
        self.assertIsNotNone(res.hold_playback_seconds)

        # TTS active -> echo suppressed
        t += 1.5
        for i in range(4):
            e = gate.process(chunk, chunk_db=-40.0, seconds_since_audible=0.05, now=t + i * 0.1)
            self.assertTrue(e.suppressed_echo)
            self.assertNotEqual(e.to_send[0], chunk)

        # Loud speech over TTS -> 2-chunk barge-in
        t += 0.5
        b1 = gate.process(chunk, chunk_db=-20.0, seconds_since_audible=0.05, now=t)
        self.assertFalse(b1.did_barge_in)
        b2 = gate.process(chunk, chunk_db=-20.0, seconds_since_audible=0.05, now=t + 0.1)
        self.assertTrue(b2.did_barge_in)
        self.assertGreaterEqual(len(b2.to_send), 2)

        # Repetition loop detector
        guard = EchoLoopGuard()
        self.assertFalse(guard.record_and_detect_repetition_loop("Yes.", now=10.0))
        self.assertFalse(guard.record_and_detect_repetition_loop("Yes.", now=10.4))
        self.assertTrue(guard.record_and_detect_repetition_loop("Yes.", now=10.8))

    def test_tts_clause_sanitizer_and_hallucination_guard(self) -> None:
        self.assertIsNone(sanitize_clause_for_tts("uh,"))
        self.assertIsNone(sanitize_clause_for_tts("  uh, um  "))
        self.assertEqual(
            sanitize_clause_for_tts(", and also uh dimension image, Xianlu Lipu,"),
            "and also dimension image, Xianlu Lipu.",
        )
        max_dur = max_expected_tts_duration_seconds("and also dimension image, Xianlu Lipu.")
        self.assertGreaterEqual(max_dur, 5.0)
        self.assertLessEqual(max_dur, 8.0)
        self.assertGreater(25.6, max_dur)

    def test_gemini_protocol_and_voice_service_parsing(self) -> None:
        setup_str = GeminiLiveProtocol.make_setup_json(
            target_language_code="zh-Hans",
            echo_target_language=False,
            system_instruction="Keep SDK untranslated.",
            resumption_handle="h-123",
        )
        payload = json.loads(setup_str)["setup"]
        self.assertEqual(payload["model"], "models/gemini-3.5-live-translate-preview")
        self.assertEqual(payload["generationConfig"]["translationConfig"]["targetLanguageCode"], "zh-Hans")
        self.assertEqual(payload["sessionResumption"]["handle"], "h-123")

        resp = {
            "steps": [
                {"type": "model_output", "content": [{"type": "audio", "data": "QUJD"}, {"type": "audio", "data": "UklGRg=="}]}
            ]
        }
        self.assertEqual(GeminiVoiceService.find_last_audio_data(resp), "UklGRg==")

    def test_qwen_livetranslate_protocol_urls_and_voice_clone(self) -> None:
        cfg_bj = LiveSubConfig(qwen_region="cn-beijing", qwen_model="qwen3.8-livetranslate-flash-realtime")
        self.assertIn("dashscope.aliyuncs.com/api-ws/v1/realtime?model=qwen3.8-livetranslate-flash-realtime", QwenLiveTranslateProtocol.websocket_url(cfg_bj))

        cfg_ws = LiveSubConfig(qwen_region="cn-beijing", qwen_workspace_id="ws-abc", qwen_model="qwen3.8-livetranslate-flash-realtime")
        self.assertIn("wss://ws-abc.cn-beijing.maas.aliyuncs.com/api-ws/v1/realtime", QwenLiveTranslateProtocol.websocket_url(cfg_ws))

        cfg_sg = LiveSubConfig(qwen_region="ap-southeast-1")
        self.assertIn("dashscope-intl.aliyuncs.com", QwenLiveTranslateProtocol.websocket_url(cfg_sg))

        upd = json.loads(
            QwenLiveTranslateProtocol.make_session_update_json(
                target_language_code="en",
                want_audio=True,
                voice_clone_mode="once",
            )
        )
        self.assertEqual(upd["type"], "session.update")
        self.assertTrue(upd["session"]["enable_voice_clone"])
        self.assertEqual(upd["session"]["voice_clone_options"]["frequency"], "once")
        self.assertEqual(upd["session"]["translation_options"]["target_language"], "en")

    def test_openai_and_custom_realtime_protocols(self) -> None:
        url = OpenAIRealtimeProtocol.websocket_url("wss://api.openai.com/v1/realtime", "gpt-realtime-translate")
        self.assertEqual(url, "wss://api.openai.com/v1/realtime?model=gpt-realtime-translate")

        upd_t = json.loads(
            OpenAIRealtimeProtocol.make_session_update_json(
                model="gpt-realtime-translate",
                target_language_code="zh-Hans",
                want_audio=True,
                voice="alloy",
                system_instruction="",
            )
        )
        self.assertEqual(upd_t["session"]["audio"]["output"]["language"], "zh")

        # 16kHz 100ms chunk (3200B) resampled to 24kHz 100ms (4800B)
        append = json.loads(OpenAIRealtimeProtocol.make_audio_append_json(bytes(3_200)))
        self.assertEqual(append["type"], "input_audio_buffer.append")
        self.assertEqual(len(base64.b64decode(append["audio"])), 4_800)

        custom_cfg = LiveSubConfig(
            custom_ws_url="wss://api.elevenlabs.io/v1/realtime",
            custom_api_key="el-key",
            custom_model="eleven-realtime-v1",
            custom_extra_headers_json='{"xi-api-key":"el-key"}',
        )
        c_url, c_key, c_model, _v, c_hdrs = CustomRealtimeProvider._resolve_endpoint(custom_cfg)
        self.assertIn("api.elevenlabs.io", c_url)
        self.assertEqual(c_key, "el-key")
        self.assertEqual(c_model, "eleven-realtime-v1")
        self.assertEqual(c_hdrs["xi-api-key"], "el-key")

    def test_doubao_ast_protobuf_framing_and_decoding(self) -> None:
        cfg = LiveSubConfig(doubao_app_key="app123", doubao_access_key="tok456")
        hdrs = DoubaoASTProtocol.build_headers(cfg)
        self.assertEqual(hdrs["X-Api-App-Key"], "app123")
        self.assertEqual(hdrs["X-Api-Access-Key"], "tok456")
        self.assertEqual(hdrs["X-Api-Resource-Id"], "volc.service_type.10053")

        start_pb = DoubaoASTProtocol.build_start_session_payload("sid-1", "en", mode="s2s")
        self.assertGreater(len(start_pb), 20)

        # Round-trip a synthetic server translation response frame (event_id=654, text="Hello world")
        from livesub.providers.doubao_provider import _pb_bytes, _pb_str, _pb_varint

        raw_pb = _pb_varint(2, DoubaoASTProtocol.EVT_TRANSLATION_SUBTITLE_RESPONSE) + _pb_str(5, "Hello world")
        framed = DoubaoASTProtocol.pack_frame(raw_pb, compression=0x1)  # gzip compressed
        parsed = DoubaoASTProtocol.parse_server_frame(framed)
        self.assertEqual(parsed["event_id"], DoubaoASTProtocol.EVT_TRANSLATION_SUBTITLE_RESPONSE)
        self.assertEqual(parsed["text"], "Hello world")

        # Audio chunk response (event_id=352, data=b"\x01\x02\x03\x04")
        raw_aud = _pb_varint(2, DoubaoASTProtocol.EVT_TTS_RESPONSE) + _pb_bytes(4, b"\x01\x02\x03\x04")
        parsed_aud = DoubaoASTProtocol.parse_server_frame(raw_aud)
        self.assertEqual(parsed_aud["event_id"], DoubaoASTProtocol.EVT_TTS_RESPONSE)
        self.assertEqual(parsed_aud["audio"], b"\x01\x02\x03\x04")

    def test_transcript_accumulator_and_exporters(self) -> None:
        acc = TranscriptAccumulator()
        t0 = datetime(2026, 11, 30, 10, 0, 0)
        acc.append_input(SpeakerTrack.REMOTE, "Hello", "en", "zh-Hans", now=t0)
        acc.append_input(SpeakerTrack.REMOTE, "everyone.", "en", "zh-Hans", now=t0 + timedelta(seconds=0.4))
        acc.append_output(SpeakerTrack.REMOTE, "大家", "zh-Hans", now=t0 + timedelta(seconds=0.5))
        acc.append_output(SpeakerTrack.REMOTE, "好。", "zh-Hans", now=t0 + timedelta(seconds=0.6))
        acc.finalize_turn(SpeakerTrack.REMOTE)

        segs = acc.all_visible_segments
        self.assertEqual(len(segs), 1)
        self.assertEqual(segs[0].original_text, "Hello everyone.")
        self.assertEqual(segs[0].translated_text, "大家好。")

        md = TranscriptExporter.to_markdown(segs)
        self.assertIn("大家好。", md)
        srt = TranscriptExporter.to_srt(segs)
        self.assertIn("00:00:00,000 -->", srt)
        self.assertIn("[对方] 大家好。", srt)

    def test_language_bcp47_mapping(self) -> None:
        self.assertEqual(get_language("en").tts_bcp47, "en-US")
        self.assertEqual(get_language("zh-Hans").iso_short, "zh")

    def test_recommended_models_and_live_merge(self) -> None:
        for pid in ProviderID:
            recs = get_recommended_models(pid.value)
            self.assertGreater(len(recs), 0)
            default_rec = get_default_recommended_model(pid.value)
            self.assertIsNotNone(default_rec)

        self.assertEqual(
            extract_clean_model_id("gemini-3.5-live-translate-preview  [★ 推荐 · 实时同传]"),
            "gemini-3.5-live-translate-preview",
        )
        self.assertEqual(
            extract_clean_model_id("qwen3.8-livetranslate-flash-realtime · 推荐"),
            "qwen3.8-livetranslate-flash-realtime",
        )

        merged = merge_fetched_models(
            ProviderID.OPENAI.value,
            ["gpt-4o-mini", "gpt-realtime-translate", "gpt-realtime-custom-2026"],
        )
        ids = [m.model_id for m in merged]
        # No duplicates and recommended model comes first
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids[0], "gpt-realtime-translate")
        self.assertIn("gpt-realtime-custom-2026", ids)
        self.assertEqual(
            derive_models_http_url("wss://relay.example.com/v1/realtime?model=foo"),
            "https://relay.example.com/v1/models",
        )

    def test_voice_upload_clamp_quality_and_gemini_400_diagnostics(self) -> None:
        # 31.5s clip must be safely clamped to <= 29.5s so Gemini never throws 400 (>30s)
        long_pcm = _make_sine_pcm16(320.0, 31.5, rate=24_000, amp=0.25)
        long_wav = encode_canonical_wav(long_pcm, sample_rate=24_000)
        con_pcm = _make_sine_pcm16(260.0, 4.0, rate=24_000, amp=0.3)
        con_wav = encode_canonical_wav(con_pcm, sample_rate=24_000)

        body, src_dur, con_dur = GeminiVoiceService.build_create_voice_body(
            source_wav=long_wav,
            consent_wav=con_wav,
            display_name="我的音色",
            language_code="en-US",
            include_language_code=False,
        )
        self.assertLessEqual(src_dur, 29.55)
        self.assertGreaterEqual(src_dur, 29.0)
        self.assertGreaterEqual(con_dur, 3.0)
        self.assertNotIn("language_code", body["voice"])
        self.assertEqual(body["voice"]["type"], "replicated")

        # Silent audio must be caught locally before hitting the API
        silent_wav = encode_canonical_wav(bytes(24_000 * 2 * 12), sample_rate=24_000)
        diag = inspect_wav_quality(silent_wav, min_duration_sec=10.0, max_duration_sec=30.0)
        self.assertTrue(diag.valid_wav)
        self.assertLess(diag.rms_db, -50.0)
        self.assertIsNotNone(diag.warning)

        # Actionable Chinese diagnostics for 400 consent mismatch and 403 tier error
        err_consent = GeminiVoiceService.format_voice_error(400, "Consent phrase didn't match")
        self.assertIn("en-US", err_consent)
        self.assertIn("阿里云千问", err_consent)
        err_tier = GeminiVoiceService.format_voice_error(403, "Tier 1 required")
        self.assertIn("Tier 1", err_tier)

    def test_qwen_voice_clone_enrollment_payload_and_urls(self) -> None:
        self.assertEqual(
            QwenVoiceCloneService.customization_url("cn-beijing", ""),
            "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/customization",
        )
        self.assertEqual(
            QwenVoiceCloneService.customization_url("ap-southeast-1", ""),
            "https://dashscope-intl.aliyuncs.com/api/v1/services/audio/tts/customization",
        )
        self.assertEqual(
            QwenVoiceCloneService.customization_url("cn-beijing", "ws123"),
            "https://ws123.cn-beijing.maas.aliyuncs.com/api/v1/services/audio/tts/customization",
        )

        wav = encode_canonical_wav(_make_sine_pcm16(300.0, 6.0, rate=24_000, amp=0.35), sample_rate=24_000)
        payload = QwenVoiceCloneService.build_create_payload(
            wav_bytes=wav,
            display_name="我的千问音色",
            target_model="qwen3-tts-vc-realtime",
        )
        self.assertEqual(payload["model"], "qwen-voice-enrollment")
        self.assertEqual(payload["input"]["action"], "create")
        self.assertEqual(payload["input"]["target_model"], "qwen3-tts-vc-realtime")
        self.assertTrue(payload["input"]["audio"]["data"].startswith("data:audio/wav;base64,"))
        self.assertTrue(payload["input"]["preferred_name"].isascii())

    def test_multi_provider_voice_config_and_virtual_cable_detection(self) -> None:
        cfg = LiveSubConfig(
            provider=ProviderID.GEMINI.value,
            voice_clone_provider=VoiceCloneProviderID.QWEN.value,
            qwen_cloned_voice_id="qwen3-tts-vc-realtime-livesub-abc",
            qwen_cloned_voice_name="张三声音",
            onboarding_completed=True,
        )
        vp, vid, vname = cfg.active_cloned_voice_summary()
        self.assertEqual((vp, vid, vname), ("qwen", "qwen3-tts-vc-realtime-livesub-abc", "张三声音"))
        self.assertIsNotNone(cfg.missing_credentials_message())

        devs = [
            AudioDeviceInfo("out:Speakers", 0, "Realtek Speakers", 2, 48000, False, True, is_virtual=False),
            AudioDeviceInfo("out:Steam", 2, "Steam Streaming Speakers", 2, 48000, False, True, is_virtual=True),
            AudioDeviceInfo("out:CABLE Input", 1, "CABLE Input (VB-Audio Virtual Cable)", 2, 48000, False, True, is_virtual=True),
        ]
        inputs = [
            AudioDeviceInfo("in:Mic", 3, "USB Microphone", 1, 48000, True, False, is_virtual=False),
            AudioDeviceInfo("in:CABLE Output", 4, "CABLE Output (VB-Audio Virtual Cable)", 2, 48000, True, False, is_virtual=True),
        ]
        virtuals = detect_virtual_cable_outputs(devs)
        self.assertGreaterEqual(len(virtuals), 1)
        # B2 & B5: VB-Cable prioritized over Steam, paired with CABLE Output, and treated as echo-safe
        pairs = MeetingVirtualMicManager.discover_pairs(devs, inputs)
        self.assertEqual(pairs[0].output_device.id, "out:CABLE Input")
        self.assertIsNotNone(pairs[0].input_device)
        assert pairs[0].input_device is not None
        self.assertEqual(pairs[0].input_device.id, "in:CABLE Output")
        self.assertTrue(pairs[-1].is_non_passthrough)
        self.assertTrue(is_likely_headphones("CABLE Input (VB-Audio Virtual Cable)"))
        self.assertFalse(is_likely_headphones("Steam Streaming Speakers"))
        self.assertTrue(
            MeetingVirtualMicManager.is_device_matching_virtual_input(
                "in:CABLE Output", "out:CABLE Input", devs, inputs
            )
        )

    def test_cross_lingual_repeated_utterance_echo_guard_b7(self) -> None:
        guard = EchoLoopGuard()
        guard.record_user_utterance("我们把上线时间定在下周二吧", now=100.0)
        # 4s later while TTS is audible (<1.2s), nearly identical Chinese echo must be rejected
        self.assertTrue(
            guard.detect_repeated_utterance_echo(
                "我们把上线时间定在下周二",
                seconds_since_tts_audible=0.3,
                now=104.0,
            )
        )
        # Different sentence or when TTS is silent must pass
        self.assertFalse(
            guard.detect_repeated_utterance_echo(
                "接下来看下测试进度",
                seconds_since_tts_audible=0.3,
                now=104.5,
            )
        )
        self.assertFalse(
            guard.detect_repeated_utterance_echo(
                "我们把上线时间定在下周二",
                seconds_since_tts_audible=2.5,
                now=104.0,
            )
        )


if __name__ == "__main__":
    unittest.main()
