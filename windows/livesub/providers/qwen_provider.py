"""Alibaba Cloud DashScope / Model Studio Qwen LiveTranslate provider
(`qwen3.8-livetranslate-flash-realtime` & `qwen3.5-livetranslate-flash-realtime`).

Supports:
- Direct mainland China Beijing endpoint & Singapore international endpoint
- Built-in zero-extra-cost real-time voice cloning (`once` / `always` / `never`)
- Simultaneous bilingual transcription + 24 kHz translated speech output
"""

from __future__ import annotations

import asyncio
import base64
import json
import uuid
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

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


class QwenLiveTranslateProtocol:
    DEFAULT_MODEL = "qwen3.8-livetranslate-flash-realtime"

    @classmethod
    def websocket_url(cls, config: LiveSubConfig) -> str:
        model = config.qwen_model.strip() or cls.DEFAULT_MODEL
        custom = config.qwen_custom_ws_url.strip()
        if custom:
            if "model=" in custom:
                return custom
            sep = "&" if "?" in custom else "?"
            return f"{custom}{sep}{urlencode({'model': model})}"

        ws_id = config.qwen_workspace_id.strip()
        region = config.qwen_region.strip() or "cn-beijing"
        qs = urlencode({"model": model})
        if ws_id:
            return f"wss://{ws_id}.{region}.maas.aliyuncs.com/api-ws/v1/realtime?{qs}"
        if region == "ap-southeast-1":
            return f"wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime?{qs}"
        return f"wss://dashscope.aliyuncs.com/api-ws/v1/realtime?{qs}"

    @staticmethod
    def make_session_update_json(
        target_language_code: str,
        want_audio: bool,
        voice_clone_mode: str = "once",
        fallback_voice: str = "Cherry",
        glossary_prompt: str = "",
    ) -> str:
        lang_spec = get_language(target_language_code)
        modalities: List[str] = ["text", "audio"] if want_audio else ["text"]

        clone_mode = voice_clone_mode if voice_clone_mode in ("once", "always", "never") else "once"
        enable_clone = clone_mode != "never" and want_audio

        audio_output: Dict[str, Any] = {
            "voice": "default" if enable_clone else (fallback_voice or "Cherry"),
        }
        if enable_clone:
            audio_output["voice_clone"] = {"mode": clone_mode}

        session: Dict[str, Any] = {
            "modalities": modalities,
            "output_modalities": modalities,
            "input_audio_format": "pcm16",
            "output_audio_format": "pcm24",
            "voice": "default" if enable_clone else (fallback_voice or "Cherry"),
            "enable_voice_clone": enable_clone,
            "voice_clone_options": {"frequency": clone_mode},
            "audio": {
                "input": {"turn_detection": {"type": "server_vad"}},
                "output": audio_output,
            },
            "translation_options": {
                "target_language": lang_spec.iso_short,
            },
        }
        if glossary_prompt.strip():
            session["instructions"] = glossary_prompt.strip()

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
        return json.dumps(
            {
                "event_id": f"aud_{uuid.uuid4().hex[:10]}",
                "type": "input_audio_buffer.append",
                "audio": base64.b64encode(pcm16k_mono).decode("ascii"),
            }
        )


class QwenLiveTranslateProvider(RealtimeTranslateProvider):
    metadata = ProviderMetadata(
        provider_id=ProviderID.QWEN,
        display_name=ProviderID.QWEN.display_name,
        short_label=ProviderID.QWEN.short_label,
        supports_native_voice_clone=True,
        china_direct_friendly=True,
        description="国内直连（北京/新加坡节点），平均延迟 ~2.3s，原生自带免费实时声音复刻与多说话人区分。",
    )

    def __init__(self, track: SpeakerTrack, on_event: EventCallback) -> None:
        super().__init__(track, on_event)
        self._running = False
        self._ws: Any = None
        self._ready = False
        self._send_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=48)
        self._loop_task: Optional[asyncio.Task[None]] = None

    async def connect(self, options: SessionOptions) -> None:
        await self.disconnect()
        api_key = options.config.qwen_api_key.strip()
        if not api_key:
            self.on_event(
                ProviderEvent(
                    kind=ProviderEventType.STATE_CHANGED,
                    state=TrackConnectionState.ERROR,
                    error_message="请先填写阿里云百炼 DashScope API Key。",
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
        cfg = options.config
        url = QwenLiveTranslateProtocol.websocket_url(cfg)
        headers = {"Authorization": f"Bearer {cfg.qwen_api_key.strip()}"}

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
                    update_msg = QwenLiveTranslateProtocol.make_session_update_json(
                        target_language_code=options.target_language_code,
                        want_audio=options.want_audio_output,
                        voice_clone_mode=cfg.qwen_voice_clone_mode,
                        fallback_voice=cfg.qwen_voice,
                        glossary_prompt=options.glossary_prompt,
                    )
                    await ws.send(update_msg)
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
                LiveSubLogger.log(f"Qwen-{self.track.value}", f"ws error: {err_str}")
                if any(k in err_str for k in ("401", "403", "InvalidApiKey")):
                    self.on_event(
                        ProviderEvent(
                            kind=ProviderEventType.STATE_CHANGED,
                            state=TrackConnectionState.ERROR,
                            error_message=f"阿里云百炼鉴权失败：{err_str}",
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
                await ws.send(QwenLiveTranslateProtocol.make_audio_append_json(chunk))

    def _handle_event(self, evt: Dict[str, Any]) -> None:
        etype = str(evt.get("type") or "")

        if etype in (
            "conversation.item.input_audio_transcription.delta",
            "conversation.item.input_audio_transcription.text",
            "conversation.item.input_audio_transcription.completed",
        ):
            text = evt.get("delta") or evt.get("stash") or evt.get("transcript") or evt.get("text") or ""
            if text:
                self.on_event(
                    ProviderEvent(
                        kind=ProviderEventType.INPUT_TRANSCRIPT,
                        text=str(text),
                        language_code=evt.get("language"),
                    )
                )
        elif etype in (
            "response.audio_transcript.delta",
            "response.output_audio_transcript.delta",
            "response.text.delta",
        ):
            delta = evt.get("delta") or ""
            if delta:
                self.on_event(
                    ProviderEvent(kind=ProviderEventType.OUTPUT_TRANSCRIPT, text=str(delta))
                )
        elif etype in ("response.audio.delta", "response.output_audio.delta"):
            b64 = evt.get("delta") or ""
            if b64:
                self.on_event(
                    ProviderEvent(
                        kind=ProviderEventType.AUDIO_PCM24K,
                        audio_pcm24k=base64.b64decode(b64),
                    )
                )
        elif etype in ("response.done", "response.audio_transcript.done", "response.output_audio_transcript.done"):
            self.on_event(ProviderEvent(kind=ProviderEventType.TURN_COMPLETE))
        elif etype == "input_audio_buffer.speech_started":
            self.on_event(ProviderEvent(kind=ProviderEventType.INTERRUPTED))
        elif etype == "error":
            err = evt.get("error")
            msg = err.get("message") if isinstance(err, dict) else str(err or evt)
            LiveSubLogger.log(f"Qwen-{self.track.value}", f"server error: {msg}")
            self.on_event(
                ProviderEvent(
                    kind=ProviderEventType.STATE_CHANGED,
                    state=TrackConnectionState.ERROR,
                    error_message=f"千问服务端错误：{msg}",
                )
            )

    @classmethod
    async def test_connection(cls, config: LiveSubConfig) -> Tuple[bool, str]:
        import websockets

        api_key = config.qwen_api_key.strip()
        if not api_key:
            return False, "请先填写阿里云百炼 DashScope API Key。"
        url = QwenLiveTranslateProtocol.websocket_url(config)
        try:
            async with websockets.connect(
                url,
                additional_headers={"Authorization": f"Bearer {api_key}"},
                open_timeout=12,
            ) as ws:
                await ws.send(
                    QwenLiveTranslateProtocol.make_session_update_json(
                        target_language_code=config.remote_target_language,
                        want_audio=True,
                        voice_clone_mode=config.qwen_voice_clone_mode,
                        fallback_voice=config.qwen_voice,
                    )
                )
                raw = await asyncio.wait_for(ws.recv(), timeout=12)
                evt = json.loads(raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw)
                if evt.get("type") == "error":
                    return False, f"千问拒绝连接：{evt.get('error')}"
                return True, f"连接成功！已就绪（{config.qwen_model} · {evt.get('type', 'connected')}）。"
        except Exception as exc:
            return False, f"千问连接失败：{exc}"
