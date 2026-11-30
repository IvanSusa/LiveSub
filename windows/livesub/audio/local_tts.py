"""Real-time local translated voice output router supporting:
1. Current provider's native 24 kHz audio stream (Gemini / Qwen real-time clone / OpenAI / Doubao)
2. Gemini My Voice (replicated voice via gemini-3.8-flash-tts with language lock + hallucination guard)
3. Windows offline system TTS (SAPI5 via pyttsx3, routed to any Windows output device / VB-Cable)
4. Custom OpenAI-compatible `/v1/audio/speech` TTS (ElevenLabs / Cartesia / OpenAI / Fish Audio)
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from livesub.audio.wasapi_engine import PCMStreamPlayer
from livesub.core.echo_guards import max_expected_tts_duration_seconds, sanitize_clause_for_tts
from livesub.core.logger import LiveSubLogger
from livesub.core.models import LocalTTSEngineMode
from livesub.core.transcript import TranscriptAccumulator
from livesub.providers.gemini_provider import GeminiVoiceService


@dataclass
class LocalTTSSettings:
    enabled: bool = False
    mode: LocalTTSEngineMode = LocalTTSEngineMode.PROVIDER_NATIVE
    output_device_id: str = ""
    volume: float = 0.90
    speech_rate: float = 1.05
    target_language_bcp47: str = "en-US"
    gemini_api_key: str = ""
    my_voice_id: str = ""
    custom_tts_url: str = ""
    custom_tts_api_key: str = ""
    custom_tts_model: str = ""
    custom_tts_voice: str = ""


class LocalTTSEngine:
    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        on_speaking_changed: Optional[Callable[[bool], None]] = None,
    ) -> None:
        self._loop = loop
        self._lock = threading.Lock()
        self._player = PCMStreamPlayer(on_activity_changed=on_speaking_changed)
        self._settings = LocalTTSSettings()
        self._pending_text = ""
        self._generation = 0
        self._chain_tail: Optional[asyncio.Future[None]] = None

    @property
    def is_actively_speaking(self) -> bool:
        return self._player.is_actively_playing

    @property
    def seconds_since_audible_output(self) -> float:
        return self._player.seconds_since_audible_output

    def hold_playback(self, seconds: float) -> None:
        self._player.hold_playback(seconds)

    def apply(self, settings: LocalTTSSettings) -> None:
        with self._lock:
            changed_mode = (self._settings.mode != settings.mode) or (not settings.enabled)
            self._settings = settings
            if changed_mode:
                self._pending_text = ""
                self._generation += 1
                self._chain_tail = None
        self._player.set_enabled(settings.enabled, settings.volume, settings.output_device_id)

    def handle_provider_native_pcm24k(self, pcm_bytes: bytes) -> None:
        with self._lock:
            active = self._settings.enabled and self._settings.mode == LocalTTSEngineMode.PROVIDER_NATIVE
        if active:
            self._player.enqueue_pcm24k_int16(pcm_bytes)

    def handle_translated_text_fragment(self, fragment: str) -> None:
        with self._lock:
            active = self._settings.enabled and self._settings.mode != LocalTTSEngineMode.PROVIDER_NATIVE
            if not active:
                return
            self._pending_text = TranscriptAccumulator.merge_fragment(self._pending_text, fragment)
            clauses = self._extract_clauses_locked(force_flush=False)
            current_settings = self._settings
        for clause in clauses:
            self._dispatch_clause(clause, current_settings)

    def finish_turn(self) -> None:
        with self._lock:
            if not self._settings.enabled:
                self._pending_text = ""
                return
            mode = self._settings.mode
            current_settings = self._settings
            clauses = [] if mode == LocalTTSEngineMode.PROVIDER_NATIVE else self._extract_clauses_locked(force_flush=True)

        if mode == LocalTTSEngineMode.PROVIDER_NATIVE:
            self._player.flush_stream_tail()
        else:
            for clause in clauses:
                self._dispatch_clause(clause, current_settings)

    def speak_test_sample(
        self,
        settings: LocalTTSSettings,
        text: str = "Hello everyone, this is my real-time English translation voice.",
    ) -> str:
        forced = LocalTTSSettings(**{**settings.__dict__, "enabled": True})
        self.apply(forced)
        if forced.mode == LocalTTSEngineMode.GEMINI_MY_VOICE:
            if not forced.my_voice_id:
                return "尚未生成「我的音色」，请先在下方录制并生成。"
            self._dispatch_clause(text, forced)
            return "正在用你的 Gemini 复刻音色合成试听…"
        if forced.mode == LocalTTSEngineMode.CUSTOM_OPENAI_TTS:
            if not forced.custom_tts_url or not forced.custom_tts_api_key:
                return "请先填写自定义 TTS 地址与 API Key。"
            self._dispatch_clause(text, forced)
            return "正在通过自定义 TTS 接口合成试听…"
        self._dispatch_clause(text, LocalTTSSettings(**{**forced.__dict__, "mode": LocalTTSEngineMode.WINDOWS_SYSTEM}))
        if forced.mode == LocalTTSEngineMode.PROVIDER_NATIVE:
            return "已向所选输出设备播放本地试听（同传时将直接播放当前模型原生 24kHz 语音流）。"
        return "正在通过 Windows 本地系统语音播放试听…"

    def flush_playback(self) -> None:
        with self._lock:
            self._pending_text = ""
            self._generation += 1
            self._chain_tail = None
        self._player.flush()

    def stop(self) -> None:
        with self._lock:
            self._pending_text = ""
            self._generation += 1
            self._chain_tail = None
        self._player.stop()

    # MARK: - Clause extraction

    def _extract_clauses_locked(self, force_flush: bool) -> List[str]:
        ready: List[str] = []
        boundaries = set(".!?;。！？；")
        while True:
            split_idx = next((i for i, ch in enumerate(self._pending_text) if ch in boundaries), -1)
            if split_idx >= 0:
                raw = self._pending_text[: split_idx + 1]
                self._pending_text = self._pending_text[split_idx + 1 :].lstrip()
                clean = sanitize_clause_for_tts(raw)
                if clean:
                    ready.append(clean)
            elif len(self._pending_text) >= 85 and "," in self._pending_text:
                idx = self._pending_text.rfind(",")
                raw = self._pending_text[: idx + 1]
                self._pending_text = self._pending_text[idx + 1 :].lstrip()
                clean = sanitize_clause_for_tts(raw)
                if clean:
                    ready.append(clean)
            else:
                break

        if force_flush and self._pending_text.strip():
            clean = sanitize_clause_for_tts(self._pending_text)
            self._pending_text = ""
            if clean:
                ready.append(clean)
        return ready

    def _dispatch_clause(self, text: str, settings: LocalTTSSettings) -> None:
        clean = sanitize_clause_for_tts(text) or text
        if settings.mode == LocalTTSEngineMode.GEMINI_MY_VOICE:
            self._enqueue_async_tts(clean, settings, use_custom=False)
        elif settings.mode == LocalTTSEngineMode.CUSTOM_OPENAI_TTS:
            self._enqueue_async_tts(clean, settings, use_custom=True)
        elif settings.mode == LocalTTSEngineMode.WINDOWS_SYSTEM:
            asyncio.run_coroutine_threadsafe(self._speak_windows_sapi(clean, settings), self._loop)

    def _enqueue_async_tts(self, clean_text: str, settings: LocalTTSSettings, use_custom: bool) -> None:
        async def _submit() -> None:
            with self._lock:
                prev = self._chain_tail
                gen = self._generation

            synth_task = asyncio.create_task(
                self._synthesize_custom_tts(clean_text, settings)
                if use_custom
                else self._synthesize_my_voice_guarded(clean_text, settings)
            )

            async def _play_in_order() -> None:
                if prev is not None:
                    try:
                        await prev
                    except BaseException:
                        pass
                result = await synth_task
                with self._lock:
                    if self._generation != gen:
                        return
                if result is None:
                    await self._speak_windows_sapi(clean_text, settings)
                    return
                audio_bytes, is_wav = result
                if is_wav:
                    self._player.enqueue_wav_bytes(audio_bytes)
                else:
                    self._player.enqueue_pcm24k_int16(audio_bytes)
                    self._player.flush_stream_tail()

            tail = asyncio.create_task(_play_in_order())
            with self._lock:
                self._chain_tail = tail

        asyncio.run_coroutine_threadsafe(_submit(), self._loop)

    async def _synthesize_my_voice_guarded(
        self,
        clean_text: str,
        settings: LocalTTSSettings,
    ) -> Optional[tuple[bytes, bool]]:
        if not settings.my_voice_id or not settings.gemini_api_key:
            return None
        max_sec = max_expected_tts_duration_seconds(clean_text)
        lang = settings.target_language_bcp47
        primary_style = (
            "clear, natural, concise spoken English" if lang.startswith("en") else "clear, natural, concise delivery"
        )
        for attempt in (1, 2):
            style = (
                primary_style
                if attempt == 1
                else "strictly verbatim, concise spoken English, stop immediately at the final word"
            )
            try:
                audio, is_wav = await GeminiVoiceService.synthesize(
                    api_key=settings.gemini_api_key,
                    voice_id=settings.my_voice_id,
                    text=clean_text,
                    language_code=lang,
                    style=style,
                )
                dur = GeminiVoiceService.audio_duration_seconds(audio, is_wav)
                if dur > max_sec:
                    LiveSubLogger.log(
                        "MyVoice",
                        f"HALLUCINATION guard attempt={attempt} dur={dur:.1f}s > max={max_sec:.1f}s text='{clean_text}'",
                    )
                    continue
                LiveSubLogger.log("MyVoice", f"synth ok dur={dur:.1f}s (max {max_sec:.1f}s) text='{clean_text}'")
                return audio, is_wav
            except Exception as exc:
                LiveSubLogger.log("MyVoice", f"synthesize failed attempt={attempt}: {exc}")
                return None
        return None

    async def _synthesize_custom_tts(
        self,
        clean_text: str,
        settings: LocalTTSSettings,
    ) -> Optional[tuple[bytes, bool]]:
        import httpx

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    settings.custom_tts_url.strip(),
                    headers={
                        "Authorization": f"Bearer {settings.custom_tts_api_key.strip()}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": settings.custom_tts_model.strip() or "gpt-4o-mini-tts",
                        "voice": settings.custom_tts_voice.strip() or "alloy",
                        "input": clean_text,
                        "response_format": "wav",
                    },
                )
                if not (200 <= resp.status_code < 300):
                    LiveSubLogger.log("CustomTTS", f"HTTP {resp.status_code}: {resp.text[:200]}")
                    return None
                data = resp.content
                is_wav = len(data) > 12 and data[:4] == b"RIFF"
                return data, is_wav
        except Exception as exc:
            LiveSubLogger.log("CustomTTS", f"error: {exc}")
            return None

    async def _speak_windows_sapi(self, text: str, settings: LocalTTSSettings) -> None:
        """Offline Windows SAPI5 synthesis rendered to a temporary WAV and played through PCMStreamPlayer."""

        def _render() -> Optional[bytes]:
            try:
                import pyttsx3  # type: ignore[import-not-found]
            except ImportError:
                return None
            tmp = Path(tempfile.gettempdir()) / f"livesub-sapi-{os.getpid()}-{threading.get_ident()}.wav"
            try:
                engine = pyttsx3.init()
                engine.setProperty("rate", int(185 * max(0.75, min(1.45, settings.speech_rate))))
                engine.save_to_file(text, str(tmp))
                engine.runAndWait()
                if tmp.exists():
                    return tmp.read_bytes()
            except Exception as exc:
                LiveSubLogger.log("WinTTS", f"SAPI5 synthesis failed: {exc}")
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
            return None

        wav = await asyncio.to_thread(_render)
        if wav:
            self._player.enqueue_wav_bytes(wav)
