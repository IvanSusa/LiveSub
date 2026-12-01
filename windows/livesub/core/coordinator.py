"""Central coordinator connecting Windows WASAPI audio capture, pluggable translation providers,
echo/hallucination guards, local TTS, multi-provider voice replication, model catalog, and UI observers.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional, Tuple

from livesub.audio.local_tts import LocalTTSEngine, LocalTTSSettings
from livesub.audio.meeting_virtual_mic import MeetingVirtualMicManager, VirtualMicPair
from livesub.audio.wasapi_engine import (
    AudioCaptureStream,
    AudioDeviceCatalog,
    PCMStreamPlayer,
    VoiceSampleRecorder,
    detect_virtual_cable_outputs,
    is_likely_headphones,
    is_likely_virtual_device,
)
from livesub.core.audio_dsp import (
    compute_decibels,
    inspect_wav_quality,
    prepare_wav_for_voice_upload,
    wav_duration_seconds,
)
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
    VoiceCloneProviderID,
    get_language,
    get_voice_samples_dir,
)
from livesub.core.transcript import TranscriptAccumulator, TranscriptExporter
from livesub.providers import (
    ClonedVoiceInfo,
    ElevenLabsVoiceCloneService,
    GeminiVoiceService,
    ModelOption,
    ProviderEvent,
    ProviderEventType,
    ProviderRegistry,
    QwenVoiceCloneService,
    RealtimeTranslateProvider,
    SessionOptions,
    fetch_available_models,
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
        self._last_level_ui_notify = 0.0

        # Hardware catalogs (cached in memory; refreshed asynchronously to never block GUI thread)
        self.loopback_devices: List[AudioDeviceInfo] = []
        self.input_devices: List[AudioDeviceInfo] = []
        self.output_devices: List[AudioDeviceInfo] = []
        self.running_meeting_apps: List[Tuple[str, str]] = []
        self._hw_refresh_in_flight = False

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

        # Multi-provider Voice Replication ("我的音色") state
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

        self.refresh_sample_durations()
        self.refresh_hardware_catalogs_async()

    def _run_loop(self) -> None:
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    def set_ui_callback(self, callback: Callable[[], None]) -> None:
        self._on_ui_changed = callback

    def _notify_ui(self) -> None:
        cb = self._on_ui_changed
        if cb is not None:
            cb()

    def _notify_ui_throttled_level(self, speaking_changed: bool) -> None:
        now = time.monotonic()
        if speaking_changed or (now - self._last_level_ui_notify) >= 0.12:
            self._last_level_ui_notify = now
            self._notify_ui()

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
                self.restart_session()
                return
        self._notify_ui()

    def refresh_hardware_catalogs(self) -> None:
        self.loopback_devices, self.input_devices, self.output_devices = AudioDeviceCatalog.list_devices()
        self.running_meeting_apps = MeetingVirtualMicManager.detect_running_meeting_apps()
        self._update_headphone_flag()
        self._notify_ui()

    def refresh_hardware_catalogs_async(self, on_done: Optional[Callable[[], None]] = None) -> None:
        """Enumerates WASAPI devices & running meeting apps on a background thread so opening
        Settings never blocks or stutters the Qt GUI thread.
        """
        if self._hw_refresh_in_flight:
            return
        self._hw_refresh_in_flight = True

        async def _run() -> None:
            try:
                lb, ins, outs = await asyncio.to_thread(AudioDeviceCatalog.list_devices)
                apps = await asyncio.to_thread(MeetingVirtualMicManager.detect_running_meeting_apps)
                self.loopback_devices = lb
                self.input_devices = ins
                self.output_devices = outs
                self.running_meeting_apps = apps
                self._update_headphone_flag()
                self._notify_ui()
                if on_done is not None:
                    on_done()
            finally:
                self._hw_refresh_in_flight = False

        asyncio.run_coroutine_threadsafe(_run(), self._loop)

    def _resolve_cached_output_device(self, device_id: str) -> Optional[AudioDeviceInfo]:
        outs = self.output_devices
        if device_id:
            for d in outs:
                if d.id == device_id:
                    return d
        for d in outs:
            if d.is_default:
                return d
        return outs[0] if outs else None

    @property
    def virtual_cable_outputs(self) -> List[AudioDeviceInfo]:
        pairs = self.virtual_mic_pairs
        return [p.output_device for p in pairs if not p.is_non_passthrough]

    @property
    def virtual_mic_pairs(self) -> List[VirtualMicPair]:
        return MeetingVirtualMicManager.discover_pairs(self.output_devices, self.input_devices)

    def _effective_output_device_id(self) -> str:
        if self.config.meeting_mode_enabled:
            if self.config.meeting_output_device_id:
                return self.config.meeting_output_device_id
            vc = self.virtual_cable_outputs
            if vc:
                return vc[0].id
        return self.config.local_tts_output_device_id

    def _update_headphone_flag(self) -> None:
        out_id = self._effective_output_device_id()
        dev = self._resolve_cached_output_device(out_id)
        self.headphones_detected = is_likely_headphones(dev.name) if dev else False

    def set_meeting_mode(self, enabled: bool) -> Tuple[bool, str]:
        """Toggles direct-to-meeting virtual mic mode ('入麦'). Auto-selects best VB-Cable output,
        enables continuous interpretation, and protects against mic self-loop.
        """
        if enabled:
            pairs = [p for p in self.virtual_mic_pairs if not p.is_non_passthrough]
            if not pairs:
                self.last_banner_error = "未检测到 VB-Cable 等直通虚拟声卡，请先在「⚙ 设置 → TTS 与我的音色」安装免费 VB-Cable。"
                self._notify_ui()
                return False, self.last_banner_error
            chosen = next(
                (p for p in pairs if p.output_device.id == self.config.meeting_output_device_id),
                pairs[0],
            )
            self.config.meeting_output_device_id = chosen.output_device.id
            self.config.meeting_mode_enabled = True
            self.config.local_tts_enabled = True
            self.config.local_tts_duplex_mode = DuplexMode.CONTINUOUS_HEADPHONES.value
            # Self-loop guard: if local mic accidentally points to the paired CABLE Output, reset to system default mic
            if MeetingVirtualMicManager.is_device_matching_virtual_input(
                self.config.local_input_device_id,
                chosen.output_device.id,
                self.output_devices,
                self.input_devices,
            ):
                self.config.local_input_device_id = ""
            self.last_banner_error = None
            self.save_config(restart_if_needed=False)
            return True, f"已开启虚拟麦入麦（输出：{chosen.output_device.name} · 会议软件麦克风选：{chosen.meeting_mic_label}）"
        self.config.meeting_mode_enabled = False
        self.config.meeting_passthrough_enabled = False
        self.save_config(restart_if_needed=False)
        return True, "已关闭虚拟麦入麦模式。"

    def set_meeting_passthrough(self, enabled: bool) -> None:
        """Toggles low-latency original voice passthrough ('原声') directly into the virtual mic."""
        if enabled and not self.config.meeting_mode_enabled:
            return
        self.config.meeting_passthrough_enabled = enabled
        if enabled:
            self._local_tts.flush_playback()
        self.save_config(restart_if_needed=False)

    def run_virtual_mic_loopback_test(self, output_device_id: str, on_done: Callable[[bool, float, str], None]) -> None:
        async def _run() -> None:
            ok, db, msg = await asyncio.to_thread(MeetingVirtualMicManager.run_loopback_test, output_device_id)
            on_done(ok, db, msg)

        asyncio.run_coroutine_threadsafe(_run(), self._loop)

    @property
    def active_provider_label(self) -> str:
        try:
            return ProviderID(self.config.provider).short_label
        except ValueError:
            return self.config.provider

    @property
    def missing_credentials_message(self) -> Optional[str]:
        return self.config.missing_credentials_message()

    @property
    def has_hidden_history_on_hud(self) -> bool:
        return self.hud_visible_start_index > 0 and not self.hud_segments and bool(self.all_segments)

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

    def restart_session(self) -> None:
        if not self.is_session_running:
            return
        self.stop_session()
        asyncio.run_coroutine_threadsafe(self._delayed_restart_async(), self._loop)

    async def _delayed_restart_async(self) -> None:
        await asyncio.sleep(0.18)
        if not self.is_session_running:
            self.start_session()

    def start_session(self) -> None:
        if self.is_session_running:
            return
        if not self.config.remote_enabled and not self.config.local_enabled:
            self.last_banner_error = "请至少开启「对方声音」或「我的麦克风」中的一路音频。"
            self._notify_ui()
            return
        missing = self.missing_credentials_message
        if missing:
            self.last_banner_error = missing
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
            changed = speaking != self.remote_speaking
            self.remote_audio_level = level
            self.remote_speaking = speaking
            self._notify_ui_throttled_level(changed)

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

        def _on_raw_pcm16k(raw_chunk: bytes) -> None:
            if self.config.meeting_mode_enabled and self.config.meeting_passthrough_enabled:
                self._local_tts.feed_passthrough_pcm16k(raw_chunk)

        def _on_chunk(chunk: bytes) -> None:
            # While original-voice passthrough ('原声') is active, pause sending mic to translation API
            if self.config.meeting_mode_enabled and self.config.meeting_passthrough_enabled:
                return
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
            new_speaking = False if suppressed else speaking
            changed = new_speaking != self.local_speaking
            self.local_audio_level = 0.0 if suppressed else level
            self.local_speaking = new_speaking
            self._notify_ui_throttled_level(changed)

        try:
            self._local_capture.start(
                self.config.local_input_device_id,
                _on_chunk,
                _on_level,
                on_raw_pcm16k=_on_raw_pcm16k,
            )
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
            secs_audible = self._local_tts.seconds_since_audible_output
            tts_recent = secs_audible < 3.0
            if (
                track is SpeakerTrack.REMOTE
                and self.config.meeting_mode_enabled
                and self.config.meeting_monitor_enabled
                and self._local_tts.seconds_since_monitor_audible < 2.5
            ):
                # Windows WASAPI Loopback protection when user enables headphone monitor
                if self._echo_loop_guard.is_likely_self_echo(
                    input_text=event.text,
                    detected_language=event.language_code,
                    target_language=self.config.local_target_language,
                    echo_target_language=False,
                    is_tts_recently_active=True,
                ):
                    return
            if (
                track is SpeakerTrack.LOCAL
                and self.config.local_tts_enabled
                and not self.is_continuous_interpretation
            ):
                if self._echo_loop_guard.record_and_detect_repetition_loop(event.text):
                    self._trigger_loop_breaker(f"input repetition: {event.text}")
                    return
                if self._echo_loop_guard.detect_repeated_utterance_echo(
                    input_text=event.text,
                    seconds_since_tts_audible=secs_audible,
                ):
                    self._suppress_local_turn_tts = True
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
                    self._echo_loop_guard.record_user_utterance(event.text)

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
        out_id = self._effective_output_device_id()
        out_dev = self._resolve_cached_output_device(out_id)
        out_is_virtual = bool(out_dev and is_likely_virtual_device(out_dev.name)) or self.config.meeting_mode_enabled
        mon_dev = self._resolve_cached_output_device(self.config.meeting_monitor_device_id)
        mon_is_hp = bool(mon_dev and is_likely_headphones(mon_dev.name))
        return LocalTTSSettings(
            enabled=self.is_session_running and self.config.local_tts_enabled and self.config.local_enabled,
            mode=LocalTTSEngineMode(self.config.local_tts_engine),
            output_device_id=out_id,
            volume=1.0 if self.config.meeting_mode_enabled else self.config.local_tts_volume,
            speech_rate=self.config.local_tts_speech_rate,
            target_language_bcp47=lang.tts_bcp47,
            output_is_virtual_cable=out_is_virtual,
            monitor_enabled=self.config.meeting_mode_enabled and self.config.meeting_monitor_enabled,
            monitor_device_id=self.config.meeting_monitor_device_id,
            monitor_volume=self.config.meeting_monitor_volume,
            monitor_is_headphones=mon_is_hp,
            passthrough_enabled=self.config.meeting_mode_enabled and self.config.meeting_passthrough_enabled,
            voice_clone_provider=self.config.voice_clone_provider,
            gemini_api_key=self.config.gemini_api_key.strip(),
            my_voice_id=self.config.my_voice_id.strip(),
            qwen_api_key=self.config.qwen_api_key.strip(),
            qwen_region=self.config.qwen_region.strip() or "cn-beijing",
            qwen_workspace_id=self.config.qwen_workspace_id.strip(),
            qwen_cloned_voice_id=self.config.qwen_cloned_voice_id.strip(),
            qwen_cloned_voice_model=self.config.qwen_cloned_voice_model.strip() or "qwen3-tts-vc-realtime",
            elevenlabs_api_key=self.config.elevenlabs_api_key.strip(),
            elevenlabs_voice_id=self.config.elevenlabs_voice_id.strip(),
            elevenlabs_model=self.config.elevenlabs_model.strip() or "eleven_flash_v2_5",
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

    def fetch_models_for_provider(
        self,
        provider_id: str,
        on_done: Callable[[bool, str, List[ModelOption]], None],
    ) -> None:
        cfg_snapshot = LiveSubConfig.from_dict(self.config.to_dict())

        async def _run() -> None:
            ok, msg, options = await fetch_available_models(provider_id, cfg_snapshot)
            on_done(ok, msg, options)

        asyncio.run_coroutine_threadsafe(_run(), self._loop)

    # MARK: - Voice Sample Recording & Multi-Provider Voice Replication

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

    def import_sample_wav(self, kind: str, source_file: Path) -> Tuple[bool, str]:
        """Imports a user-supplied WAV file as reference or consent sample (normalizes to 24kHz canonical WAV)."""
        try:
            raw = source_file.read_bytes()
            max_dur = 29.5 if kind == "reference" else 14.5
            diag = inspect_wav_quality(raw, min_duration_sec=2.5 if kind == "consent" else 5.0, max_duration_sec=30.0)
            if not diag.valid_wav:
                return False, diag.warning or "仅支持标准 PCM/Float WAV 文件。"
            prepared = prepare_wav_for_voice_upload(raw, trim_silence=(kind == "consent"), max_duration_sec=max_dur)
            dst = self.sample_path(kind)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(prepared)
            self.refresh_sample_durations()
            dur = self.reference_sample_seconds if kind == "reference" else self.consent_sample_seconds
            self.voice_clone_succeeded = True
            self.voice_clone_message = f"已导入「{source_file.name}」（{dur:.1f} 秒，24kHz 标准单声道 WAV）。"
            self._notify_ui()
            return True, self.voice_clone_message
        except Exception as exc:
            self.voice_clone_succeeded = False
            self.voice_clone_message = f"导入音频失败：{exc}"
            self._notify_ui()
            return False, self.voice_clone_message

    def start_sample_recording(self, kind: str) -> None:
        if self.recording_sample_kind is not None:
            return
        if self.is_session_running:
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
            # Auto-stop at 28.5s for reference so we NEVER exceed Gemini's hard 30.0s cap!
            limit = 28.5 if kind == "reference" else 13.5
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
        sample_p = self.sample_path(kind)
        diag = inspect_wav_quality(sample_p.read_bytes(), min_duration_sec=2.5, max_duration_sec=30.0) if sample_p.exists() else None
        if diag and diag.rms_db < -50.0:
            self.voice_clone_succeeded = False
            self.voice_clone_message = f"录音音量过低（{diag.rms_db:.1f} dB），几乎无声！请检查麦克风选择或调大麦克风增益后重录。"
        elif kind == "reference":
            min_req = 10.0 if self.config.voice_clone_provider == VoiceCloneProviderID.GEMINI.value else 5.0
            if secs < min_req:
                self.voice_clone_succeeded = False
                self.voice_clone_message = f"参考音频时长 {secs:.1f} 秒，当前服务商建议至少 {min_req:.0f}–28 秒，请重录。"
            else:
                self.voice_clone_succeeded = True
                self.voice_clone_message = f"参考音频已录好（{secs:.1f} 秒，音质正常）。"
        else:
            if secs < 2.5:
                self.voice_clone_succeeded = False
                self.voice_clone_message = f"授权声明仅 {secs:.1f} 秒，请完整清晰念完。"
            else:
                self.voice_clone_succeeded = True
                self.voice_clone_message = f"授权声明已录好（{secs:.1f} 秒），两段齐备后可点击「生成复刻音色」。"
        self._notify_ui()

    def play_sample(self, kind: str) -> None:
        p = self.sample_path(kind)
        if not p.exists():
            return
        self._local_tts.apply(
            LocalTTSSettings(
                enabled=True,
                output_device_id=self.config.local_tts_output_device_id,
                volume=self.config.local_tts_volume,
            )
        )
        self._local_tts._player.enqueue_wav_bytes(p.read_bytes())

    @property
    def can_create_my_voice(self) -> bool:
        if self.voice_clone_busy or self.recording_sample_kind is not None:
            return False
        vp = self.config.voice_clone_provider
        if vp == VoiceCloneProviderID.GEMINI.value:
            return 10.0 <= self.reference_sample_seconds <= 30.5 and self.consent_sample_seconds >= 2.5
        if vp in (VoiceCloneProviderID.QWEN.value, VoiceCloneProviderID.ELEVENLABS.value):
            return self.reference_sample_seconds >= 5.0
        return True

    def create_my_voice(
        self,
        display_name: str,
        provider_override: Optional[str] = None,
    ) -> None:
        vp = provider_override or self.config.voice_clone_provider
        self.config.voice_clone_provider = vp
        if self.voice_clone_busy:
            return

        ref_p = self.sample_path("reference")
        con_p = self.sample_path("consent")
        if vp != VoiceCloneProviderID.CUSTOM.value and not ref_p.exists():
            self.voice_clone_succeeded = False
            self.voice_clone_message = "尚未录制或导入参考音频，请先录制 10–25 秒清晰人声。"
            self._notify_ui()
            return
        if vp == VoiceCloneProviderID.GEMINI.value and not con_p.exists():
            self.voice_clone_succeeded = False
            self.voice_clone_message = "Gemini 声音复刻需要额外录制「② 授权声明」音频。"
            self._notify_ui()
            return

        self.voice_clone_busy = True
        self.voice_clone_succeeded = True
        provider_label = VoiceCloneProviderID(vp).short_label if vp in VoiceCloneProviderID._value2member_map_ else vp
        self.voice_clone_message = f"正在优化音质并提交至「{provider_label}」克隆，约需 5–35 秒…"
        self._notify_ui()

        ref_bytes = ref_p.read_bytes() if ref_p.exists() else b""
        con_bytes = con_p.read_bytes() if con_p.exists() else b""
        cfg_snap = LiveSubConfig.from_dict(self.config.to_dict())
        name = display_name.strip() or "我的音色"

        async def _run() -> None:
            try:
                if vp == VoiceCloneProviderID.QWEN.value:
                    info = await QwenVoiceCloneService.create_voice(
                        api_key=cfg_snap.qwen_api_key,
                        source_wav=ref_bytes,
                        display_name=name,
                        target_model=cfg_snap.qwen_cloned_voice_model or QwenVoiceCloneService.DEFAULT_TARGET_MODEL,
                        region=cfg_snap.qwen_region,
                        workspace_id=cfg_snap.qwen_workspace_id,
                    )
                    self.config.qwen_cloned_voice_id = info.voice_id
                    self.config.qwen_cloned_voice_name = info.display_name
                    self.config.qwen_cloned_voice_model = info.model
                    self.config.local_tts_engine = LocalTTSEngineMode.GEMINI_MY_VOICE.value
                    self.save_config()
                    self.voice_clone_succeeded = True
                    self.voice_clone_message = (
                        f"✅ 阿里云千问音色复刻成功！「{info.display_name}」（{info.voice_id}），已设为当前 TTS 音色。"
                    )
                elif vp == VoiceCloneProviderID.ELEVENLABS.value:
                    info = await ElevenLabsVoiceCloneService.create_voice(
                        api_key=cfg_snap.elevenlabs_api_key,
                        source_wav=ref_bytes,
                        display_name=name,
                    )
                    self.config.elevenlabs_voice_id = info.voice_id
                    self.config.elevenlabs_voice_name = info.display_name
                    self.config.local_tts_engine = LocalTTSEngineMode.GEMINI_MY_VOICE.value
                    self.save_config()
                    self.voice_clone_succeeded = True
                    self.voice_clone_message = (
                        f"✅ ElevenLabs 音色复刻成功！「{info.display_name}」（{info.voice_id}），已设为当前 TTS 音色。"
                    )
                else:
                    voice = await GeminiVoiceService.create_replicated_voice(
                        api_key=cfg_snap.gemini_api_key,
                        source_wav=ref_bytes,
                        consent_wav=con_bytes,
                        display_name=name,
                        language_code=cfg_snap.consent_language,
                    )
                    self.config.my_voice_id = voice.id
                    self.config.my_voice_name = voice.display_name
                    self.config.local_tts_engine = LocalTTSEngineMode.GEMINI_MY_VOICE.value
                    self.save_config()
                    self.voice_clone_succeeded = True
                    self.voice_clone_message = (
                        f"✅ Gemini 音色复刻成功！「{voice.display_name}」（{voice.id}），已设为当前 TTS 音色。"
                    )
            except Exception as exc:
                self.voice_clone_succeeded = False
                self.voice_clone_message = str(exc)
            finally:
                self.voice_clone_busy = False
                self._notify_ui()

        asyncio.run_coroutine_threadsafe(_run(), self._loop)

    def fetch_cloud_cloned_voices(
        self,
        provider_id: str,
        on_done: Callable[[bool, str, List[ClonedVoiceInfo]], None],
    ) -> None:
        cfg_snap = LiveSubConfig.from_dict(self.config.to_dict())

        async def _run() -> None:
            try:
                if provider_id == VoiceCloneProviderID.QWEN.value:
                    voices = await QwenVoiceCloneService.list_voices(
                        api_key=cfg_snap.qwen_api_key,
                        region=cfg_snap.qwen_region,
                        workspace_id=cfg_snap.qwen_workspace_id,
                    )
                    on_done(True, f"已读取阿里云百炼云端音色 {len(voices)} 个。", voices)
                elif provider_id == VoiceCloneProviderID.ELEVENLABS.value:
                    voices = await ElevenLabsVoiceCloneService.list_voices(api_key=cfg_snap.elevenlabs_api_key)
                    on_done(True, f"已读取 ElevenLabs 音色 {len(voices)} 个。", voices)
                elif provider_id == VoiceCloneProviderID.GEMINI.value:
                    raw = await GeminiVoiceService.list_replicated_voices(api_key=cfg_snap.gemini_api_key)
                    voices = [
                        ClonedVoiceInfo(
                            provider="gemini",
                            voice_id=v.id,
                            display_name=v.display_name,
                            model=GeminiVoiceService.TTS_MODEL,
                        )
                        for v in raw
                    ]
                    on_done(True, f"已读取 Gemini 云端复刻音色 {len(voices)} 个。", voices)
                else:
                    on_done(True, "自定义克隆音色请直接填写 Voice ID。", [])
            except Exception as exc:
                on_done(False, str(exc), [])

        asyncio.run_coroutine_threadsafe(_run(), self._loop)

    def apply_cloned_voice(self, info: ClonedVoiceInfo) -> None:
        self.config.voice_clone_provider = info.provider
        if info.provider == VoiceCloneProviderID.QWEN.value:
            self.config.qwen_cloned_voice_id = info.voice_id
            self.config.qwen_cloned_voice_name = info.display_name
            if info.model:
                self.config.qwen_cloned_voice_model = info.model
        elif info.provider == VoiceCloneProviderID.ELEVENLABS.value:
            self.config.elevenlabs_voice_id = info.voice_id
            self.config.elevenlabs_voice_name = info.display_name
        elif info.provider == VoiceCloneProviderID.GEMINI.value:
            self.config.my_voice_id = info.voice_id
            self.config.my_voice_name = info.display_name
        self.config.local_tts_engine = LocalTTSEngineMode.GEMINI_MY_VOICE.value
        self.voice_clone_succeeded = True
        self.voice_clone_message = f"✅ 已绑定「{info.display_name}」（{info.voice_id}）。"
        self.save_config()

    def delete_my_voice(self, provider_override: Optional[str] = None) -> None:
        vp = provider_override or self.config.voice_clone_provider
        cfg_snap = LiveSubConfig.from_dict(self.config.to_dict())
        self.voice_clone_busy = True
        self._notify_ui()

        async def _run() -> None:
            try:
                if vp == VoiceCloneProviderID.QWEN.value and cfg_snap.qwen_cloned_voice_id.strip():
                    await QwenVoiceCloneService.delete_voice(
                        api_key=cfg_snap.qwen_api_key,
                        voice_id=cfg_snap.qwen_cloned_voice_id.strip(),
                        region=cfg_snap.qwen_region,
                        workspace_id=cfg_snap.qwen_workspace_id,
                    )
                    self.config.qwen_cloned_voice_id = ""
                    self.config.qwen_cloned_voice_name = ""
                elif vp == VoiceCloneProviderID.ELEVENLABS.value and cfg_snap.elevenlabs_voice_id.strip():
                    await ElevenLabsVoiceCloneService.delete_voice(
                        api_key=cfg_snap.elevenlabs_api_key,
                        voice_id=cfg_snap.elevenlabs_voice_id.strip(),
                    )
                    self.config.elevenlabs_voice_id = ""
                    self.config.elevenlabs_voice_name = ""
                elif cfg_snap.my_voice_id.strip():
                    await GeminiVoiceService.delete_voice(
                        api_key=cfg_snap.gemini_api_key,
                        voice_id=cfg_snap.my_voice_id.strip(),
                    )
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
