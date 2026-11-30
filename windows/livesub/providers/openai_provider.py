"""OpenAI Realtime API (`gpt-realtime-translate` / `gpt-realtime-2`) provider
and generic OpenAI-Realtime-compatible custom provider (ElevenLabs Realtime, relays, etc.).
"""

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

from livesub.core.audio_dsp import resample_pcm16_to_mono
from livesub.core.logger import LiveSubLogger
from livesub.core.models import (
    LiveSubConfig,
    ProviderID,
    SpeakerTrack,
    TrackConnectionState,
    get_language,
)
from livesub.providers.base import (
    EventCallback,
    ProviderEvent,
    ProviderEventType,
    ProviderMetadata,
    RealtimeTranslateProvider,
    SessionOptions,
)


class OpenAIRealtimeProtocol:
    DEFAULT_URL = "wss://api.openai.com/v1/realtime"
    DEFAULT_MODEL = "gpt-realtime-translate"

    @staticmethod
    def websocket_url(base_url: str, model: str) -> str:
        url = (base_url or OpenAIRealtimeProtocol.DEFAULT_URL).strip()
        m = (model or OpenAIRealtimeProtocol.DEFAULT_MODEL).strip()
        if not m or "model=" in url:
            return url
        sep = "&" if "?" in url else "?"
        return f"{url}{sep}{urlencode({'model': m})}"

    @staticmethod
    def make_session_update_json(
        model: str,
        target_language_code: str,
        want_audio: bool,
        voice: str,
        system_instruction: str,
    ) -> str:
        lang_spec = get_language(target_language_code)
        is_dedicated_translate = "translate" in model.lower()

        if is_dedicated_translate:
            session: Dict[str, Any] = {
                "audio": {
                    "input": {
                        "transcription": {"model": "gpt-realtime-whisper"},
                    },
                    "output": {
                        "language": lang_spec.iso_short,
                        "voice": voice or "alloy",
                    },
                },
            }
            if system_instruction.strip():
                session["instructions"] = system_instruction.strip()
        else:
            # General gpt-realtime-2 / compatible voice model configured strictly as simultaneous interpreter
            interpreter_prompt = (
                f"You are a strict real-time simultaneous interpreter. "
                f"Translate every incoming utterance directly into natural, concise {lang_spec.display_name} "
                f"({lang_spec.code}). Do NOT reply, do NOT converse, do NOT add commentary."
            )
            if system_instruction.strip():
                interpreter_prompt += f"\n{system_instruction.strip()}"
            session = {
                "modalities": ["text", "audio"] if want_audio else ["text"],
                "instructions": interpreter_prompt,
                "voice": voice or "alloy",
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "input_audio_transcription": {"model": "whisper-1"},
                "turn_detection": {"type": "server_vad", "silence_duration_ms": 500},
            }

        return json.dumps(
            {
                "event_id": f"evt_{uuid.uuid4().hex[:12]}",
                "type": "session.update",
                "session": session,
            },
            ensure_ascii=False,
        )

    @staticmethod
    def make_audio_append_json(pcm16k_mono: bytes) -> str:
        # OpenAI Realtime PCM16 native rate is 24 kHz mono
        pcm24k = resample_pcm16_to_mono(pcm16k_mono, src_rate=16_000, src_channels=1, dst_rate=24_000)
        return json.dumps(
            {
                "event_id": f"aud_{uuid.uuid4().hex[:10]}",
                "type": "input_audio_buffer.append",
                "audio": base64.b64encode(pcm24k).decode("ascii"),
            }
        )


class OpenAIRealtimeProvider(RealtimeTranslateProvider):
    metadata = ProviderMetadata(
        provider_id=ProviderID.OPENAI,
        display_name=ProviderID.OPENAI.display_name,
        short_label=ProviderID.OPENAI.short_label,
        supports_native_voice_clone=False,
        china_direct_friendly=False,
        description="OpenAI 原生语音同传（gpt-realtime-translate / gpt-realtime-2），支持自定义中转 WSS 地址。",
    )

    def __init__(self, track: SpeakerTrack, on_event: EventCallback) -> None:
        super().__init__(track, on_event)
        self._running = False
        self._ws: Any = None
        self._ready = False
        self._send_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=48)
        self._loop_task: Optional[asyncio.Task[None]] = None

    @classmethod
    def _resolve_endpoint(cls, config: LiveSubConfig) -> Tuple[str, str, str, str, Dict[str, str]]:
        """Returns `(url, api_key, model, voice, extra_headers)`."""
        model = config.openai_model.strip() or OpenAIRealtimeProtocol.DEFAULT_MODEL
        url = OpenAIRealtimeProtocol.websocket_url(config.openai_ws_url, model)
        headers: Dict[str, str] = {"OpenAI-Beta": "realtime=v1"}
        return url, config.openai_api_key.strip(), model, config.openai_voice or "alloy", headers

    async def connect(self, options: SessionOptions) -> None:
        await self.disconnect()
        _url, api_key, _model, _voice, _extra = self._resolve_endpoint(options.config)
        if not api_key:
            self.on_event(
                ProviderEvent(
                    kind=ProviderEventType.STATE_CHANGED,
                    state=TrackConnectionState.ERROR,
                    error_message=f"请先填写 {self.metadata.short_label} API Key。",
                )
            )
            return
        self._running = True
        self._loop_task = asyncio.create_task(self._session_loop(options))

    async def send_audio_chunk(self, pcm16k_mono: bytes) -> None:
        if not self._running or not self._ready:
            return
        if self._send_queue.full():
            try:
                self._send_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._send_queue.put_nowait(pcm16k_mono)
        except asyncio.QueueFull:
            pass

    async def disconnect(self) -> None:
        self._running = False
        self._ready = False
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._loop_task is not None:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except BaseException:
                pass
            self._loop_task = None

    async def _session_loop(self, options: SessionOptions) -> None:
        import websockets

        backoff = 1.0
        url, api_key, model, voice, extra_headers = self._resolve_endpoint(options.config)
        headers = {"Authorization": f"Bearer {api_key}", **extra_headers}

        while self._running:
            self._ready = False
            self.on_event(
                ProviderEvent(
                    kind=ProviderEventType.STATE_CHANGED,
                    state=TrackConnectionState.CONNECTING if backoff <= 1.0 else TrackConnectionState.RECONNECTING,
                )
            )
            try:
                async with websockets.connect(
                    url,
                    additional_headers=headers,
                    max_size=8 * 1024 * 1024,
                    ping_interval=20,
                ) as ws:
                    self._ws = ws
                    await ws.send(
                        OpenAIRealtimeProtocol.make_session_update_json(
                            model=model,
                            target_language_code=options.target_language_code,
                            want_audio=options.want_audio_output,
                            voice=voice,
                            system_instruction=options.system_instruction,
                        )
                    )
                    self._ready = True
                    backoff = 1.0
                    self.on_event(
                        ProviderEvent(kind=ProviderEventType.STATE_CHANGED, state=TrackConnectionState.LIVE)
                    )

                    sender = asyncio.create_task(self._sender_loop(ws))
                    try:
                        async for raw in ws:
                            if not self._running:
                                break
                            text_raw = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
                            self._handle_event(json.loads(text_raw))
                    finally:
                        sender.cancel()
                        try:
                            await sender
                        except BaseException:
                            pass
            except asyncio.CancelledError:
                break
            except Exception as exc:
                err_str = str(exc)
                LiveSubLogger.log(f"OpenAI-{self.track.value}", f"ws error: {err_str}")
                if any(k in err_str for k in ("401", "403", "invalid_api_key")):
                    self.on_event(
                        ProviderEvent(
                            kind=ProviderEventType.STATE_CHANGED,
                            state=TrackConnectionState.ERROR,
                            error_message=f"{self.metadata.short_label} 鉴权失败：{err_str}",
                        )
                    )
                    self._running = False
                    break
                if self._running:
                    self.on_event(
                        ProviderEvent(
                            kind=ProviderEventType.STATE_CHANGED,
                            state=TrackConnectionState.RECONNECTING,
                            error_message=err_str,
                        )
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(10.0, backoff * 1.8)

        self._ws = None
        self._ready = False

    async def _sender_loop(self, ws: Any) -> None:
        while self._running:
            chunk = await self._send_queue.get()
            if self._ready:
                await ws.send(OpenAIRealtimeProtocol.make_audio_append_json(chunk))

    def _handle_event(self, evt: Dict[str, Any]) -> None:
        etype = str(evt.get("type") or "")
        if etype in (
            "conversation.item.input_audio_transcription.delta",
            "conversation.item.input_audio_transcription.completed",
        ):
            text = evt.get("delta") or evt.get("transcript") or ""
            if text:
                self.on_event(
                    ProviderEvent(kind=ProviderEventType.INPUT_TRANSCRIPT, text=str(text))
                )
        elif etype in (
            "response.output_audio_transcript.delta",
            "response.audio_transcript.delta",
            "response.output_text.delta",
            "response.text.delta",
        ):
            delta = evt.get("delta") or ""
            if delta:
                self.on_event(
                    ProviderEvent(kind=ProviderEventType.OUTPUT_TRANSCRIPT, text=str(delta))
                )
        elif etype in ("response.output_audio.delta", "response.audio.delta"):
            b64 = evt.get("delta") or ""
            if b64:
                self.on_event(
                    ProviderEvent(
                        kind=ProviderEventType.AUDIO_PCM24K,
                        audio_pcm24k=base64.b64decode(b64),
                    )
                )
        elif etype == "response.done":
            self.on_event(ProviderEvent(kind=ProviderEventType.TURN_COMPLETE))
        elif etype == "input_audio_buffer.speech_started":
            self.on_event(ProviderEvent(kind=ProviderEventType.INTERRUPTED))
        elif etype == "error":
            err = evt.get("error")
            msg = err.get("message") if isinstance(err, dict) else str(err or evt)
            LiveSubLogger.log(f"OpenAI-{self.track.value}", f"server error: {msg}")
            self.on_event(
                ProviderEvent(
                    kind=ProviderEventType.STATE_CHANGED,
                    state=TrackConnectionState.ERROR,
                    error_message=f"{self.metadata.short_label} 错误：{msg}",
                )
            )

    @classmethod
    async def test_connection(cls, config: LiveSubConfig) -> Tuple[bool, str]:
        import websockets

        url, api_key, model, voice, extra = cls._resolve_endpoint(config)
        if not url:
            return False, "请先填写 WebSocket 地址。"
        if not api_key:
            return False, f"请先填写 {cls.metadata.short_label} API Key。"
        try:
            async with websockets.connect(
                url,
                additional_headers={"Authorization": f"Bearer {api_key}", **extra},
                open_timeout=12,
            ) as ws:
                raw = await asyncio.wait_for(ws.recv(), timeout=12)
                evt = json.loads(raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw)
                if evt.get("type") == "error":
                    return False, f"服务端拒绝：{evt.get('error')}"
                return True, f"连接成功！（模型：{model or '默认'} · 事件：{evt.get('type', 'ok')}）"
        except Exception as exc:
            return False, f"连接失败：{exc}"


class CustomRealtimeProvider(OpenAIRealtimeProvider):
    """Drop-in adapter for ANY OpenAI-Realtime-compatible endpoint
    (e.g. ElevenLabs Realtime Translation, Azure OpenAI Realtime, custom proxies, or new models).
    """

    metadata = ProviderMetadata(
        provider_id=ProviderID.CUSTOM_REALTIME,
        display_name=ProviderID.CUSTOM_REALTIME.display_name,
        short_label=ProviderID.CUSTOM_REALTIME.short_label,
        supports_native_voice_clone=True,
        china_direct_friendly=True,
        description="兼容 OpenAI Realtime 协议的任意模型/平台（如 ElevenLabs Realtime、中转网关或未来新模型）。",
    )

    @classmethod
    def _resolve_endpoint(cls, config: LiveSubConfig) -> Tuple[str, str, str, str, Dict[str, str]]:
        model = config.custom_model.strip()
        url = OpenAIRealtimeProtocol.websocket_url(config.custom_ws_url.strip(), model)
        extra: Dict[str, str] = {}
        raw_headers = config.custom_extra_headers_json.strip()
        if raw_headers:
            try:
                parsed = json.loads(raw_headers)
                if isinstance(parsed, dict):
                    extra = {str(k): str(v) for k, v in parsed.items()}
            except Exception:
                pass
        return url, config.custom_api_key.strip(), model, config.custom_voice.strip() or "alloy", extra
