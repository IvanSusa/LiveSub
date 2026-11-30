"""Central coordinator connecting Windows WASAPI audio capture, pluggable translation providers,
echo/hallucination guards, local TTS, voice replication, and UI observers.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from livesub.audio.local_tts import LocalTTSEngine, LocalTTSSettings
from livesub.audio.wasapi_engine import (
    AudioCaptureStream,
    AudioDeviceCatalog,
    PCMStreamPlayer,
    VoiceSampleRecorder,
    is_likely_headphones,
)
from livesub.core.audio_dsp import compute_decibels, wav_duration_seconds
from livesub.core.echo_guards import EchoBargeInGate, EchoLoopGuard
from livesub.core.logger import LiveSubLogger
from livesub.core.models import (
    AudioDeviceInfo,
    ConfigStore,
    DuplexMode,
    LiveSubConfig,
    LocalTTSEngineMode,
    ProviderID,
    SpeakerTrack,
    SubtitleSegment,
    TrackConnectionState,
    get_language,
    get_voice_samples_dir,
)
from livesub.core.transcript import TranscriptAccumulator, TranscriptExporter
from livesub.providers import (
    GeminiVoiceService,
    ProviderEvent,
    ProviderEventType,
    ProviderRegistry,
    RealtimeTranslateProvider,
    SessionOptions,
)


class MeetingTranslatorCoordinator:
    """Thread-safe controller owning a dedicated background asyncio event loop."""

    def __init__(self, on_ui_changed: Optional[Callable[[], None]] = None) -> None:
        self._store = ConfigStore()
        self.config: LiveSubConfig = self._store.load()
        self._on_ui_changed = on_ui_changed

        # Background asyncio loop thread for all WebSocket & HTTP calls
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(target=self._run_loop, name="LiveSubAsyncLoop", daemon=True)
        self._loop_thread.start()

        # Live runtime state
        self.is_session_running = False
        self.remote_state = TrackConnectionState.IDLE
        self.local_state = TrackConnectionState.IDLE
        self.remote_audio_level = 0.0
        self.remote_speaking = False
        self.local_audio_level = 0.0
        self.local_speaking = False
        self.is_local_tts_speaking = False
        self.last_banner_error: Optional[str] = None
        self.elapsed_seconds = 0
        self.headphones_detected = False

        # Hardware catalogs
        self.loopback_devices: List[AudioDeviceInfo] = []
        self.input_devices: List[AudioDeviceInfo] = []
        self.output_devices: List[AudioDeviceInfo] = []

        # Transcript state
        self._accumulator = TranscriptAccumulator()
        self.all_segments: List[SubtitleSegment] = []
        self.hud_visible_start_index = 0

        # Audio capture & output engines
        self._remote_capture = AudioCaptureStream(
            is_loopback=True,
            silence_gate_enabled=self.config.silence_gate_enabled,
            silence_threshold_db=self.config.silence_threshold_db,
        )
        self._local_capture = AudioCaptureStream(
            is_loopback=False,
            silence_gate_enabled=self.config.silence_gate_enabled,
            silence_threshold_db=self.config.silence_threshold_db,
        )
        self._remote_player = PCMStreamPlayer()
        self._local_tts = LocalTTSEngine(
            loop=self._loop,
            on_speaking_changed=self._on_local_tts_speaking_changed,
        )
        self._echo_gate = EchoBargeInGate()
        self._echo_gate.set_mode(DuplexMode(self.config.local_tts_duplex_mode))
        self._echo_loop_guard = EchoLoopGuard()
        self._suppress_local_turn_tts = False
        self._last_loop_reset = 0.0

        # Active providers
        self._remote_provider: Optional[RealtimeTranslateProvider] = None
        self._local_provider: Optional[RealtimeTranslateProvider] = None
        self._timer_task: Optional[asyncio.Task[None]] = None

        # Voice replication ("我的音色") state
        self._sample_recorder = VoiceSampleRecorder()
        self.recording_sample_kind: Optional[str] = None  # "reference" | "consent" | None
        self.recording_level = 0.0
        self.recording_seconds = 0.0
        self.reference_sample_seconds = 0.0
        self.consent_sample_seconds = 0.0
        self.voice_clone_busy = False
        self.voice_clone_message: Optional[str] = None
        self.voice_clone_succeeded = False
        self._rec_timer_task: Optional[asyncio.Task[None]] = None

        self.refresh_hardware_catalogs()
        self.refresh_sample_durations()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def set_ui_callback(self, callback: Callable[[], None]) -> None:
        self._on_ui_changed = callback

    def _notify_ui(self) -> None:
        cb = self._on_ui_changed
        if cb is not None:
            cb()

    def save_config(self, restart_if_needed: bool = False) -> None:
        self._store.save(self.config)
        self._remote_capture.update_gate(self.config.silence_gate_enabled, self.config.silence_threshold_db)
        self._local_capture.update_gate(self.config.silence_gate_enabled, self.config.silence_threshold_db)
        self._echo_gate.set_mode(DuplexMode(self.config.local_tts_duplex_mode))
        self._update_headphone_flag()
        if self.is_session_running:
            self._remote_player.set_enabled(
                self.config.play_remote_translated_audio,
                self.config.remote_audio_volume,
            )
            self._local_tts.apply(self._current_local_tts_settings())
            if restart_if_needed:
                self.stop_session()
                self.start_session()
        self._notify_ui()

    def refresh_hardware_catalogs(self) -> None:
        self.loopback_devices, self.input_devices, self.output_devices = AudioDeviceCatalog.list_devices()
        self._update_headphone_flag()
        self._notify_ui()

    def _update_headphone_flag(self) -> None:
        dev = AudioDeviceCatalog.resolve_device(self.config.local_tts_output_device_id, want_output=True)
        self.headphones_detected = is_likely_headphones(dev.name) if dev else False

    @property
    def active_provider_label(self) -> str:
        try:
            return ProviderID(self.config.provider).short_label
        except ValueError:
            return self.config.provider

    @property
    def is_continuous_interpretation(self) -> bool:
        return self.config.local_tts_duplex_mode == DuplexMode.CONTINUOUS_HEADPHONES.value

    def set_continuous_interpretation(self, enabled: bool) -> None:
        self.config.local_tts_duplex_mode = (
            DuplexMode.CONTINUOUS_HEADPHONES.value if enabled else DuplexMode.SMART_TURN_TAKING.value
        )
        if enabled and not self.config.local_tts_enabled:
            self.config.local_tts_enabled = True
        self.save_config()

    @property
    def hud_segments(self) -> List[SubtitleSegment]:
        start = max(0, min(self.hud_visible_start_index, len(self.all_segments)))
        visible = self.all_segments[start:]
        limit = max(1, min(6, self.config.max_visible_segments))
        return visible[-limit:]

    @property
    def formatted_duration(self) -> str:
        hrs, rem = divmod(self.elapsed_seconds, 3600)
        mins, secs = divmod(rem, 60)
        return f"{hrs}:{mins:02d}:{secs:02d}" if hrs else f"{mins:02d}:{secs:02d}"

    @property
    def overall_status_label(self) -> str:
        if not self.is_session_running:
            return "待机"
        if self.remote_state == TrackConnectionState.LIVE or self.local_state == TrackConnectionState.LIVE:
            return f"实时同传中 · {self.active_provider_label}"
        if self.remote_state == TrackConnectionState.RECONNECTING or self.local_state == TrackConnectionState.RECONNECTING:
            return "重连中…"
        return "正在连接…"

    # MARK: - Session Lifecycle

    def toggle_session(self) -> None:
        if self.is_session_running:
            self.stop_session()
        else:
            self.start_session()

    def start_session(self) -> None:
        if self.is_session_running:
            return
        if not self.config.remote_enabled and not self.config.local_enabled:
            self.last_banner_error = "请至少开启「对方声音」或「我的麦克风」中的一路音频。"
            self._notify_ui()
            return
        if self.recording_sample_kind is not None:
            self.stop_sample_recording()

        self.last_banner_error = None
        self.is_session_running = True
        self.elapsed_seconds = 0
        self._echo_gate.reset()
        self._echo_loop_guard.reset()
        self._suppress_local_turn_tts = False

        self._remote_player.set_enabled(
            self.config.play_remote_translated_audio,
            self.config.remote_audio_volume,
        )
        self._local_tts.apply(self._current_local_tts_settings())

        asyncio.run_coroutine_threadsafe(self._start_tracks_async(), self._loop)
        self._notify_ui()

    def stop_session(self) -> None:
        if not self.is_session_running:
            return
        self.is_session_running = False
        self._remote_capture.stop()
        self._local_capture.stop()
        self._remote_player.stop()
        self._local_tts.stop()
        self._echo_gate.reset()
        self._echo_loop_guard.reset()
        self.remote_state = TrackConnectionState.IDLE
        self.local_state = TrackConnectionState.IDLE
        self.remote_audio_level = 0.0
        self.local_audio_level = 0.0
        self.remote_speaking = False
        self.local_speaking = False
        self.is_local_tts_speaking = False
        self._accumulator.finalize_all()
        self.all_segments = self._accumulator.all_visible_segments
        asyncio.run_coroutine_threadsafe(self._stop_tracks_async(), self._loop)
        self._notify_ui()

    async def _start_tracks_async(self) -> None:
        if self._timer_task is not None:
            self._timer_task.cancel()
        self._timer_task = asyncio.create_task(self._elapsed_timer())

        if self.config.remote_enabled:
            await self._start_remote_track_async()
        if self.config.local_enabled:
            await self._start_local_track_async()

    async def _stop_tracks_async(self) -> None:
        if self._timer_task is not None:
            self._timer_task.cancel()
            self._timer_task = None
        if self._remote_provider is not None:
            await self._remote_provider.disconnect()
            self._remote_provider = None
        if self._local_provider is not None:
            await self._local_provider.disconnect()
            self._local_provider = None

    async def _elapsed_timer(self) -> None:
        while self.is_session_running:
            await asyncio.sleep(1.0)
            if not self.is_session_running:
                break
            self.elapsed_seconds += 1
            self._notify_ui()

    async def _start_remote_track_async(self) -> None:
        if self._remote_provider is not None:
            await self._remote_provider.disconnect()

        provider = ProviderRegistry.create(
            self.config.provider,
            track=SpeakerTrack.REMOTE,
            on_event=lambda evt: self._handle_provider_event(SpeakerTrack.REMOTE, evt),
        )
        self._remote_provider = provider

        opts = SessionOptions(
            track=SpeakerTrack.REMOTE,
            target_language_code=self.config.remote_target_language,
            echo_target_language=self.config.echo_target_language,
            system_instruction=self._build_system_instruction(SpeakerTrack.REMOTE),
            glossary_prompt=self.config.glossary_prompt,
            want_audio_output=self.config.play_remote_translated_audio,
            config=self.config,
        )
        await provider.connect(opts)

        def _on_chunk(chunk: bytes) -> None:
            asyncio.run_coroutine_threadsafe(provider.send_audio_chunk(chunk), self._loop)

        def _on_level(level: float, speaking: bool) -> None:
            self.remote_audio_level = level
            self.remote_speaking = speaking
            self._notify_ui()

        try:
            self._remote_capture.start(self.config.remote_device_id, _on_chunk, _on_level)
        except Exception as exc:
            self.remote_state = TrackConnectionState.ERROR
            self.last_banner_error = f"对方声音捕获失败：{exc}"
            await provider.disconnect()
            self._notify_ui()

    async def _start_local_track_async(self) -> None:
        if self._local_provider is not None:
            await self._local_provider.disconnect()

        provider = ProviderRegistry.create(
            self.config.provider,
            track=SpeakerTrack.LOCAL,
            on_event=lambda evt: self._handle_provider_event(SpeakerTrack.LOCAL, evt),
        )
        self._local_provider = provider

        want_native_audio = (
            self.config.local_tts_enabled
            and self.config.local_tts_engine == LocalTTSEngineMode.PROVIDER_NATIVE.value
        )
        opts = SessionOptions(
            track=SpeakerTrack.LOCAL,
            target_language_code=self.config.local_target_language,
            echo_target_language=self.config.echo_target_language,
            system_instruction=self._build_system_instruction(SpeakerTrack.LOCAL),
            glossary_prompt=self.config.glossary_prompt,
            want_audio_output=want_native_audio,
            config=self.config,
        )
        await provider.connect(opts)

        def _on_chunk(chunk: bytes) -> None:
            db = compute_decibels(chunk)
            gated = self._echo_gate.process(
                chunk=chunk,
                chunk_db=db,
                seconds_since_audible=self._local_tts.seconds_since_audible_output,
            )
            if gated.hold_playback_seconds is not None:
                self._local_tts.hold_playback(gated.hold_playback_seconds)
            if gated.did_barge_in:
                LiveSubLogger.log("EchoGate", f"barge-in ({db:.1f} dB) -> hold TTS playback")
            for c in gated.to_send:
                asyncio.run_coroutine_threadsafe(provider.send_audio_chunk(c), self._loop)

        def _on_level(level: float, speaking: bool) -> None:
            suppressed = self._echo_gate.is_suppressing_echo(self._local_tts.seconds_since_audible_output)
            self.local_audio_level = 0.0 if suppressed else level
            self.local_speaking = False if suppressed else speaking
            self._notify_ui()

        try:
            self._local_capture.start(self.config.local_input_device_id, _on_chunk, _on_level)
        except Exception as exc:
            self.local_state = TrackConnectionState.ERROR
            self.last_banner_error = f"麦克风捕获失败：{exc}"
            await provider.disconnect()
            self._notify_ui()

    def _handle_provider_event(self, track: SpeakerTrack, event: ProviderEvent) -> None:
        target_lang = (
            self.config.remote_target_language
            if track is SpeakerTrack.REMOTE
            else self.config.local_target_language
        )

        if event.kind == ProviderEventType.STATE_CHANGED and event.state is not None:
            if track is SpeakerTrack.REMOTE:
                self.remote_state = event.state
            else:
                self.local_state = event.state
            if event.state == TrackConnectionState.ERROR and event.error_message:
                self.last_banner_error = f"{track.display_name}通道：{event.error_message}"
            self._notify_ui()
            return

        if event.kind == ProviderEventType.INPUT_TRANSCRIPT and event.text:
            LiveSubLogger.log(f"Transcript-{track.value}", f"IN: {event.text}")
            tts_recent = self._local_tts.seconds_since_audible_output < 3.0
            if (
                track is SpeakerTrack.LOCAL
                and self.config.local_tts_enabled
                and not self.is_continuous_interpretation
            ):
                if self._echo_loop_guard.record_and_detect_repetition_loop(event.text):
                    self._trigger_loop_breaker(f"input repetition: {event.text}")
                    return
                if self._echo_loop_guard.is_likely_self_echo(
                    input_text=event.text,
                    detected_language=event.language_code,
                    target_language=target_lang,
                    echo_target_language=self.config.echo_target_language,
                    is_tts_recently_active=tts_recent,
                ):
                    self._suppress_local_turn_tts = True
                    self._local_tts.flush_playback()
                    return
                if EchoLoopGuard.contains_cjk(event.text):
                    self._suppress_local_turn_tts = False

            self._accumulator.append_input(
                speaker=track,
                text=event.text,
                language_code=event.language_code,
                target_language_code=target_lang,
            )
            self.all_segments = self._accumulator.all_visible_segments
            self._notify_ui()
            return

        if event.kind == ProviderEventType.OUTPUT_TRANSCRIPT and event.text:
            LiveSubLogger.log(f"Transcript-{track.value}", f"OUT: {event.text}")
            if track is SpeakerTrack.LOCAL:
                if self._echo_loop_guard.record_and_detect_repetition_loop(event.text):
                    self._trigger_loop_breaker(f"output repetition: {event.text}")
                    return
                if self._suppress_local_turn_tts:
                    return
            self._accumulator.append_output(
                speaker=track,
                text=event.text,
                target_language_code=target_lang,
            )
            if track is SpeakerTrack.LOCAL and self.config.local_tts_enabled:
                self._echo_loop_guard.record_spoken_tts(event.text)
                self._local_tts.handle_translated_text_fragment(event.text)
            self.all_segments = self._accumulator.all_visible_segments
            self._notify_ui()
            return

        if event.kind == ProviderEventType.AUDIO_PCM24K and event.audio_pcm24k:
            if track is SpeakerTrack.REMOTE and self.config.play_remote_translated_audio:
                self._remote_player.enqueue_pcm24k_int16(event.audio_pcm24k)
            elif track is SpeakerTrack.LOCAL and self.config.local_tts_enabled and not self._suppress_local_turn_tts:
                self._local_tts.handle_provider_native_pcm24k(event.audio_pcm24k)
            return

        if event.kind == ProviderEventType.TURN_COMPLETE:
            if track is SpeakerTrack.REMOTE and self.config.play_remote_translated_audio:
                self._remote_player.flush_stream_tail()
            elif track is SpeakerTrack.LOCAL:
                if self.config.local_tts_enabled and not self._suppress_local_turn_tts:
                    self._local_tts.finish_turn()
                self._suppress_local_turn_tts = False
            self._accumulator.finalize_turn(track)
            self.all_segments = self._accumulator.all_visible_segments
            self._notify_ui()
            return

        if event.kind == ProviderEventType.INTERRUPTED:
            if track is SpeakerTrack.REMOTE:
                self._remote_player.flush()
            else:
                self._local_tts.flush_playback()

    def _trigger_loop_breaker(self, reason: str) -> None:
        now = time.monotonic()
        LiveSubLogger.log("LoopBreaker", f"triggered ({reason})")
        self._suppress_local_turn_tts = True
        self._local_tts.flush_playback()
        self._echo_loop_guard.reset()
        self._accumulator.finalize_turn(SpeakerTrack.LOCAL)
        self.all_segments = self._accumulator.all_visible_segments
        self._notify_ui()

        if self.is_session_running and self.config.local_enabled and (now - self._last_loop_reset) > 4.0:
            self._last_loop_reset = now
            asyncio.run_coroutine_threadsafe(self._start_local_track_async(), self._loop)

    def _on_local_tts_speaking_changed(self, speaking: bool) -> None:
        self.is_local_tts_speaking = speaking
        self._notify_ui()

    def _current_local_tts_settings(self) -> LocalTTSSettings:
        lang = get_language(self.config.local_target_language)
        return LocalTTSSettings(
            enabled=self.is_session_running and self.config.local_tts_enabled and self.config.local_enabled,
            mode=LocalTTSEngineMode(self.config.local_tts_engine),
            output_device_id=self.config.local_tts_output_device_id,
            volume=self.config.local_tts_volume,
            speech_rate=self.config.local_tts_speech_rate,
            target_language_bcp47=lang.tts_bcp47,
            gemini_api_key=self.config.gemini_api_key.strip(),
            my_voice_id=self.config.my_voice_id.strip(),
            custom_tts_url=self.config.custom_tts_url.strip(),
            custom_tts_api_key=self.config.custom_tts_api_key.strip(),
            custom_tts_model=self.config.custom_tts_model.strip(),
            custom_tts_voice=self.config.custom_tts_voice.strip(),
        )

    def _build_system_instruction(self, track: SpeakerTrack) -> str:
        custom = self.config.glossary_prompt.strip()
        if track is SpeakerTrack.REMOTE:
            role = "You are translating the remote meeting participant's speech accurately and naturally."
        else:
            target_name = get_language(self.config.local_target_language).display_name
            if not self.config.echo_target_language:
                role = (
                    f"You are translating the local user's speech into clean, concise {target_name} sentences "
                    f"(omit hesitation fillers like 'uh' or 'um'). CRITICAL: If incoming audio is already in "
                    f"{target_name} (speaker echo), remain completely silent and output nothing."
                )
            else:
                role = f"You are translating the local user's meeting speech into clean, concise {target_name} sentences."
        return f"{role} Domain terms & notes: {custom}" if custom else role

    # MARK: - HUD & Transcript Utilities

    def swap_languages(self) -> None:
        self.config.remote_target_language, self.config.local_target_language = (
            self.config.local_target_language,
            self.config.remote_target_language,
        )
        self.save_config(restart_if_needed=True)

    def clear_hud_screen(self) -> None:
        self._accumulator.finalize_all()
        self.all_segments = self._accumulator.all_visible_segments
        self.hud_visible_start_index = len(self.all_segments)
        self._notify_ui()

    def restore_hud_screen(self) -> None:
        self.hud_visible_start_index = 0
        self._notify_ui()

    def clear_transcript(self) -> None:
        self._accumulator.clear()
        self.all_segments = []
        self.hud_visible_start_index = 0
        self._notify_ui()

    def export_markdown(self) -> str:
        return TranscriptExporter.to_markdown(self.all_segments)

    def export_plain_text(self) -> str:
        return TranscriptExporter.to_plain_text(self.all_segments)

    def export_srt(self) -> str:
        return TranscriptExporter.to_srt(self.all_segments)

    def test_local_tts(self) -> str:
        return self._local_tts.speak_test_sample(self._current_local_tts_settings())

    def test_active_provider_connection(self, on_done: Callable[[bool, str], None]) -> None:
        provider_cls = ProviderRegistry.get(self.config.provider)
        cfg_snapshot = LiveSubConfig.from_dict(self.config.to_dict())

        async def _run() -> None:
            ok, msg = await provider_cls.test_connection(cfg_snapshot)
            on_done(ok, msg)

        asyncio.run_coroutine_threadsafe(_run(), self._loop)

    # MARK: - Voice Sample Recording & Gemini Voice Replication

    def sample_path(self, kind: str) -> Path:
        return get_voice_samples_dir() / f"{kind}.wav"

    def refresh_sample_durations(self) -> None:
        def _dur(p: Path) -> float:
            if not p.exists():
                return 0.0
            d = wav_duration_seconds(p.read_bytes())
            return d or 0.0

        self.reference_sample_seconds = _dur(self.sample_path("reference"))
        self.consent_sample_seconds = _dur(self.sample_path("consent"))

    def start_sample_recording(self, kind: str) -> None:
        if self.recording_sample_kind is not None:
            return
        stopped = self.is_session_running
        if stopped:
            self.stop_session()

        self.recording_sample_kind = kind
        self.recording_seconds = 0.0
        self.recording_level = 0.0
        self.voice_clone_succeeded = True
        self.voice_clone_message = "正在启动麦克风录制…"
        self._notify_ui()

        def _on_level(lvl: float) -> None:
            self.recording_level = lvl

        try:
            used_name, fell_back = self._sample_recorder.start(
                device_id=self.config.local_input_device_id,
                output_path=self.sample_path(kind),
                on_level=_on_level,
            )
            if fell_back:
                self.voice_clone_message = f"原选麦克风离线，已改用「{used_name}」录制中，请开始说话…"
            else:
                self.voice_clone_message = f"正在用「{used_name}」录制中，请开始说话…"
        except Exception as exc:
            self.recording_sample_kind = None
            self.voice_clone_succeeded = False
            self.voice_clone_message = str(exc)
            self._notify_ui()
            return

        async def _poll() -> None:
            limit = 30.0 if kind == "reference" else 15.0
            while self.recording_sample_kind == kind:
                await asyncio.sleep(0.15)
                self.recording_seconds = self._sample_recorder.recorded_seconds
                self._notify_ui()
                if self.recording_seconds >= limit:
                    self.stop_sample_recording()
                    return

        self._rec_timer_task = asyncio.run_coroutine_threadsafe(_poll(), self._loop)  # type: ignore[assignment]
        self._notify_ui()

    def stop_sample_recording(self) -> None:
        kind = self.recording_sample_kind
        if kind is None:
            return
        secs = self._sample_recorder.stop()
        self.recording_sample_kind = None
        self.recording_level = 0.0
        self.refresh_sample_durations()
        if kind == "reference":
            if secs < 10.0 or secs > 30.5:
                self.voice_clone_succeeded = False
                self.voice_clone_message = f"参考音频时长 {secs:.1f} 秒，需要 10–30 秒，请重录。"
            else:
                self.voice_clone_succeeded = True
                self.voice_clone_message = f"参考音频已录好（{secs:.1f} 秒）。"
        else:
            if secs < 3.0:
                self.voice_clone_succeeded = False
                self.voice_clone_message = f"授权声明仅 {secs:.1f} 秒，请完整清晰念完。"
            else:
                self.voice_clone_succeeded = True
                self.voice_clone_message = f"授权声明已录好（{secs:.1f} 秒），两段齐备后可点击「生成我的音色」。"
        self._notify_ui()

    def play_sample(self, kind: str) -> None:
        p = self.sample_path(kind)
        if not p.exists():
            return
        self._local_tts.apply(LocalTTSSettings(enabled=True, output_device_id=self.config.local_tts_output_device_id, volume=self.config.local_tts_volume))
        self._local_tts._player.enqueue_wav_bytes(p.read_bytes())

    @property
    def can_create_my_voice(self) -> bool:
        return (
            10.0 <= self.reference_sample_seconds <= 30.5
            and self.consent_sample_seconds >= 3.0
            and not self.voice_clone_busy
        )

    def create_my_voice(self, display_name: str) -> None:
        if not self.can_create_my_voice:
            return
        ref_p = self.sample_path("reference")
        con_p = self.sample_path("consent")
        if not ref_p.exists() or not con_p.exists():
            self.voice_clone_succeeded = False
            self.voice_clone_message = "未找到录音文件，请重录。"
            self._notify_ui()
            return

        self.voice_clone_busy = True
        self.voice_clone_succeeded = True
        self.voice_clone_message = f"正在优化音量并上传核验（{self.config.consent_language}），约需 10–40 秒…"
        self._notify_ui()

        ref_bytes = ref_p.read_bytes()
        con_bytes = con_p.read_bytes()
        api_key = self.config.gemini_api_key.strip()
        lang_code = self.config.consent_language
        name = display_name.strip() or "我的音色"

        async def _run() -> None:
            try:
                voice = await GeminiVoiceService.create_replicated_voice(
                    api_key=api_key,
                    source_wav=ref_bytes,
                    consent_wav=con_bytes,
                    display_name=name,
                    language_code=lang_code,
                )
                self.config.my_voice_id = voice.id
                self.config.my_voice_name = voice.display_name
                self.config.local_tts_engine = LocalTTSEngineMode.GEMINI_MY_VOICE.value
                self.save_config()
                self.voice_clone_succeeded = True
                self.voice_clone_message = f"已生成「{voice.display_name}」（{voice.id}），并切换为当前 TTS 引擎。"
            except Exception as exc:
                self.voice_clone_succeeded = False
                self.voice_clone_message = str(exc)
            finally:
                self.voice_clone_busy = False
                self._notify_ui()

        asyncio.run_coroutine_threadsafe(_run(), self._loop)

    def delete_my_voice(self) -> None:
        vid = self.config.my_voice_id.strip()
        if not vid:
            return
        api_key = self.config.gemini_api_key.strip()
        self.voice_clone_busy = True
        self._notify_ui()

        async def _run() -> None:
            try:
                await GeminiVoiceService.delete_voice(api_key=api_key, voice_id=vid)
                self.config.my_voice_id = ""
                self.config.my_voice_name = ""
                if self.config.local_tts_engine == LocalTTSEngineMode.GEMINI_MY_VOICE.value:
                    self.config.local_tts_engine = LocalTTSEngineMode.PROVIDER_NATIVE.value
                self.save_config()
                self.voice_clone_succeeded = True
                self.voice_clone_message = "已删除该复刻音色。"
            except Exception as exc:
                self.voice_clone_succeeded = False
                self.voice_clone_message = str(exc)
            finally:
                self.voice_clone_busy = False
                self._notify_ui()

        asyncio.run_coroutine_threadsafe(_run(), self._loop)

    def shutdown(self) -> None:
        self.stop_sample_recording()
        self.stop_session()
        self._loop.call_soon_threadsafe(self._loop.stop)
