"""Google Gemini Live Translate (`gemini-3.5-live-translate-preview`) provider
and Gemini Voice Replication / TTS (`gemini-3.8-flash-tts`) REST service.
"""

from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from livesub.core.audio_dsp import (
    inspect_wav_quality,
    prepare_wav_for_voice_upload,
    wav_duration_seconds,
)
from livesub.core.logger import LiveSubLogger
from livesub.core.models import (
    LiveSubConfig,
    ProviderID,
    SpeakerTrack,
    TrackConnectionState,
)
from livesub.providers.base import (
    EventCallback,
    ProviderEvent,
    ProviderEventType,
    ProviderMetadata,
    RealtimeTranslateProvider,
    SessionOptions,
)


class GeminiLiveProtocol:
    DEFAULT_MODEL = "gemini-3.5-live-translate-preview"

    @staticmethod
    def websocket_url(api_key: str) -> str:
        qs = urlencode({"key": api_key.strip()})
        return (
            "wss://generativelanguage.googleapis.com"
            f"/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent?{qs}"
        )

    @classmethod
    def make_setup_json(
        cls,
        target_language_code: str,
        echo_target_language: bool,
        system_instruction: Optional[str],
        resumption_handle: Optional[str] = None,
        model: str = DEFAULT_MODEL,
        include_session_management: bool = True,
    ) -> str:
        model_path = model if model.startswith("models/") else f"models/{model}"
        setup: Dict[str, Any] = {
            "model": model_path,
            "inputAudioTranscription": {},
            "outputAudioTranscription": {},
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "translationConfig": {
                    "targetLanguageCode": target_language_code,
                    "echoTargetLanguage": echo_target_language,
                },
            },
        }
        if system_instruction and system_instruction.strip():
            setup["systemInstruction"] = {"parts": [{"text": system_instruction.strip()}]}
        if include_session_management:
            setup["contextWindowCompression"] = {"slidingWindow": {}}
            if resumption_handle:
                setup["sessionResumption"] = {"handle": resumption_handle}
            else:
                setup["sessionResumption"] = {}
        return json.dumps({"setup": setup}, ensure_ascii=False)

    @staticmethod
    def make_audio_chunk_json(pcm16k_mono: bytes) -> str:
        return json.dumps(
            {
                "realtimeInput": {
                    "audio": {
                        "data": base64.b64encode(pcm16k_mono).decode("ascii"),
                        "mimeType": "audio/pcm;rate=16000",
                    }
                }
            }
        )

    @staticmethod
    def parse_server_message(raw: bytes | str) -> Dict[str, Any]:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        return json.loads(raw)


class GeminiLiveProvider(RealtimeTranslateProvider):
    metadata = ProviderMetadata(
        provider_id=ProviderID.GEMINI,
        display_name=ProviderID.GEMINI.display_name,
        short_label=ProviderID.GEMINI.short_label,
        supports_native_voice_clone=False,
        china_direct_friendly=False,
        description="Google 官方低延迟双向同传（70+ 语种），支持搭配 Gemini 我的音色复刻。",
    )

    def __init__(self, track: SpeakerTrack, on_event: EventCallback) -> None:
        super().__init__(track, on_event)
        self._running = False
        self._ws: Any = None
        self._setup_ready = False
        self._resumption_handle: Optional[str] = None
        self._minimal_setup = False
        self._send_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=48)
        self._loop_task: Optional[asyncio.Task[None]] = None

    async def connect(self, options: SessionOptions) -> None:
        await self.disconnect()
        api_key = options.config.gemini_api_key.strip()
        if not api_key:
            self.on_event(
                ProviderEvent(
                    kind=ProviderEventType.STATE_CHANGED,
                    state=TrackConnectionState.ERROR,
                    error_message="请先填写 Gemini API Key。",
                )
            )
            return
        self._running = True
        self._loop_task = asyncio.create_task(self._session_loop(options))

    async def send_audio_chunk(self, pcm16k_mono: bytes) -> None:
        if not self._running or not self._setup_ready:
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
        self._setup_ready = False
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
        while not self._send_queue.empty():
            try:
                self._send_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def _session_loop(self, options: SessionOptions) -> None:
        import websockets

        backoff = 1.0
        api_key = options.config.gemini_api_key.strip()
        model = options.config.gemini_model.strip() or GeminiLiveProtocol.DEFAULT_MODEL
        url = GeminiLiveProtocol.websocket_url(api_key)

        while self._running:
            self._setup_ready = False
            self.on_event(
                ProviderEvent(
                    kind=ProviderEventType.STATE_CHANGED,
                    state=TrackConnectionState.CONNECTING if backoff <= 1.0 else TrackConnectionState.RECONNECTING,
                )
            )
            try:
                async with websockets.connect(url, max_size=8 * 1024 * 1024, ping_interval=20) as ws:
                    self._ws = ws
                    setup_payload = GeminiLiveProtocol.make_setup_json(
                        target_language_code=options.target_language_code,
                        echo_target_language=options.echo_target_language,
                        system_instruction=None if self._minimal_setup else options.system_instruction,
                        resumption_handle=None if self._minimal_setup else self._resumption_handle,
                        model=model,
                        include_session_management=not self._minimal_setup,
                    )
                    await ws.send(setup_payload)

                    sender = asyncio.create_task(self._sender_loop(ws))
                    try:
                        async for raw in ws:
                            if not self._running:
                                break
                            msg = GeminiLiveProtocol.parse_server_message(raw)
                            self._handle_message(msg)
                            if self._setup_ready:
                                backoff = 1.0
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
                LiveSubLogger.log(f"Gemini-{self.track.value}", f"ws error: {err_str}")
                if "1007" in err_str and not self._minimal_setup:
                    self._minimal_setup = True
                    continue
                if any(k in err_str for k in ("401", "403", "API_KEY_INVALID", "PERMISSION_DENIED")):
                    self.on_event(
                        ProviderEvent(
                            kind=ProviderEventType.STATE_CHANGED,
                            state=TrackConnectionState.ERROR,
                            error_message=f"Gemini 鉴权失败：{err_str}",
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
        self._setup_ready = False

    async def _sender_loop(self, ws: Any) -> None:
        silence = bytes(3_200)
        while self._running:
            try:
                chunk = await asyncio.wait_for(self._send_queue.get(), timeout=2.5)
            except asyncio.TimeoutError:
                if self._setup_ready:
                    chunk = silence
                else:
                    continue
            if self._setup_ready:
                await ws.send(GeminiLiveProtocol.make_audio_chunk_json(chunk))

    def _handle_message(self, msg: Dict[str, Any]) -> None:
        if "setupComplete" in msg:
            self._setup_ready = True
            LiveSubLogger.log(f"Gemini-{self.track.value}", "setupComplete")
            self.on_event(
                ProviderEvent(kind=ProviderEventType.STATE_CHANGED, state=TrackConnectionState.LIVE)
            )
            return

        resumption = msg.get("sessionResumptionUpdate")
        if isinstance(resumption, dict) and resumption.get("resumable") and resumption.get("newHandle"):
            self._resumption_handle = resumption["newHandle"]

        sc = msg.get("serverContent")
        if not isinstance(sc, dict):
            return

        if sc.get("interrupted"):
            self.on_event(ProviderEvent(kind=ProviderEventType.INTERRUPTED))

        inp = sc.get("inputTranscription")
        if isinstance(inp, dict) and inp.get("text"):
            self.on_event(
                ProviderEvent(
                    kind=ProviderEventType.INPUT_TRANSCRIPT,
                    text=str(inp["text"]),
                    language_code=inp.get("languageCode"),
                )
            )

        out = sc.get("outputTranscription")
        if isinstance(out, dict) and out.get("text"):
            self.on_event(
                ProviderEvent(
                    kind=ProviderEventType.OUTPUT_TRANSCRIPT,
                    text=str(out["text"]),
                )
            )

        model_turn = sc.get("modelTurn")
        if isinstance(model_turn, dict):
            for part in model_turn.get("parts") or []:
                inline = part.get("inlineData") if isinstance(part, dict) else None
                if isinstance(inline, dict) and inline.get("data"):
                    mime = str(inline.get("mimeType") or "")
                    if "audio/pcm" in mime or not mime:
                        pcm = base64.b64decode(inline["data"])
                        if pcm:
                            self.on_event(
                                ProviderEvent(
                                    kind=ProviderEventType.AUDIO_PCM24K,
                                    audio_pcm24k=pcm,
                                )
                            )

        if sc.get("turnComplete") or sc.get("generationComplete"):
            self.on_event(ProviderEvent(kind=ProviderEventType.TURN_COMPLETE))

    @classmethod
    async def test_connection(cls, config: LiveSubConfig) -> Tuple[bool, str]:
        import websockets

        api_key = config.gemini_api_key.strip()
        if not api_key:
            return False, "请先填写 Gemini API Key。"
        model = config.gemini_model.strip() or GeminiLiveProtocol.DEFAULT_MODEL
        url = GeminiLiveProtocol.websocket_url(api_key)
        try:
            async with websockets.connect(url, open_timeout=12) as ws:
                await ws.send(
                    GeminiLiveProtocol.make_setup_json(
                        target_language_code=config.remote_target_language,
                        echo_target_language=False,
                        system_instruction=None,
                        model=model,
                        include_session_management=False,
                    )
                )
                raw = await asyncio.wait_for(ws.recv(), timeout=12)
                msg = GeminiLiveProtocol.parse_server_message(raw)
                if "setupComplete" in msg:
                    return True, f"连接成功！Gemini Live Translate（{model}）握手就绪。"
                return False, f"收到非预期响应：{list(msg.keys())}"
        except Exception as exc:
            return False, f"Gemini 连接失败：{exc}"


# MARK: - Gemini Voice Replication & Replicated-Voice TTS (/v1beta/voices & /v1beta/interactions)


@dataclass
class ReplicatedVoice:
    id: str
    display_name: str


class GeminiVoiceService:
    TTS_MODEL = "gemini-3.8-flash-tts"
    CONSENT_PHRASE_ZH_CN = "我是此声音的拥有者并授权谷歌使用此声音创建语音合成模型"
    CONSENT_PHRASE_EN_US = (
        "I am the owner of this voice and I consent to Google using this voice to create a synthetic voice model."
    )
    BASE_URL = "https://generativelanguage.googleapis.com/v1beta"

    @classmethod
    def consent_phrase(cls, lang_code: str) -> str:
        return cls.CONSENT_PHRASE_EN_US if lang_code.lower().startswith("en") else cls.CONSENT_PHRASE_ZH_CN

    @classmethod
    def format_voice_error(cls, status_code: int, raw_msg: str) -> str:
        low = (raw_msg or "").lower()
        if status_code == 403 or "tier" in low or "permission" in low or "billing" in low:
            return (
                f"服务器拒绝（HTTP {status_code}）：{raw_msg}\n"
                "提示：Gemini 声音复刻要求付费层级（Tier 1 及以上）的 API 项目；"
                "若无海外付费账号，可点击上方切换为「阿里云千问声音复刻」（国内直连且无需授权声明）。"
            )
        if any(k in low for k in ("consent", "didn't match", "did not match", "phrase", "transcript", "statement")):
            return (
                f"授权声明核验未通过（HTTP {status_code}）：{raw_msg}\n"
                "建议：① 先切到「English (en-US)」流利完整念一遍英文授权声明（通过率最高，生成后依然支持中英互译合成）；"
                "② 安静环境、离麦 15–20cm、语速平稳无停顿重录；③ 或切换「阿里云千问声音复刻」（免授权语句）。"
            )
        if any(k in low for k in ("speaker", "mismatch", "different", "verification", "identity")):
            return (
                f"两段录音人声一致性核验未通过（HTTP {status_code}）：{raw_msg}\n"
                "建议：确保①参考音频与②授权声明使用同一个麦克风、在同一安静环境下以相似音量录制。"
            )
        if any(k in low for k in ("duration", "too short", "too long", "seconds", "length")):
            return (
                f"音频时长不符合要求（HTTP {status_code}）：{raw_msg}\n"
                "建议：参考音频严格保持在 12–28 秒、授权声明保持在 4–12 秒后重试。"
            )
        if any(k in low for k in ("watermark", "synthetic", "synthid", "c2pa")):
            return (
                f"检测到合成音频或回声水印（HTTP {status_code}）：{raw_msg}\n"
                "建议：关闭扬声器外放，在安静环境用真实人声重新录制两段音频。"
            )
        if status_code == 400:
            return (
                f"请求参数或音频核验失败（HTTP 400）：{raw_msg}\n"
                "排查建议：① 确认参考音频为 12–28 秒清晰真声，授权声明完整清晰（推荐 English en-US）；"
                "② 两段音频须同一麦克风录制；③ 确认 API Key 所属项目已升级 Tier 1+；"
                "④ 或直接切换「阿里云千问声音复刻」（免授权声明、国内直连）。"
            )
        return f"创建音色失败（HTTP {status_code}）：{raw_msg}"

    @classmethod
    def build_create_voice_body(
        cls,
        source_wav: bytes,
        consent_wav: bytes,
        display_name: str,
        language_code: str = "",
        include_language_code: bool = False,
    ) -> Tuple[Dict[str, Any], float, float]:
        """Prepares canonical 24kHz WAVs (clamping duration safely under Gemini's 30s limit)
        and builds the official `POST /v1beta/voices` JSON payload.
        """
        # Clamp reference to <= 29.5s (Gemini strictly rejects >30.0s with HTTP 400!)
        # and consent to <= 14.5s with clean silence trimming.
        prep_source = prepare_wav_for_voice_upload(source_wav, trim_silence=False, max_duration_sec=29.5)
        prep_consent = prepare_wav_for_voice_upload(consent_wav, trim_silence=True, max_duration_sec=14.5)
        src_dur = wav_duration_seconds(prep_source) or 0.0
        con_dur = wav_duration_seconds(prep_consent) or 0.0

        voice_obj: Dict[str, Any] = {
            "model": cls.TTS_MODEL,
            "type": "replicated",
            "display_name": (display_name or "My Voice").strip() or "My Voice",
            "replicated": {
                "source_audio": {
                    "mime_type": "audio/wav",
                    "data": base64.b64encode(prep_source).decode("ascii"),
                },
                "consent_audio": {
                    "mime_type": "audio/wav",
                    "data": base64.b64encode(prep_consent).decode("ascii"),
                },
            },
        }
        if include_language_code and language_code:
            voice_obj["language_code"] = language_code
        return {"store": True, "voice": voice_obj}, src_dur, con_dur

    @classmethod
    async def create_replicated_voice(
        cls,
        api_key: str,
        source_wav: bytes,
        consent_wav: bytes,
        display_name: str,
        language_code: str = "zh-CN",
    ) -> ReplicatedVoice:
        import httpx

        key = api_key.strip()
        if not key:
            raise ValueError("请先填写 Gemini API Key。")

        # Pre-flight local audio diagnostics to catch bad clips BEFORE hitting API 400
        src_diag = inspect_wav_quality(source_wav, min_duration_sec=10.0, max_duration_sec=30.0)
        if not src_diag.valid_wav:
            raise ValueError(f"参考音频无效：{src_diag.warning}")
        if src_diag.rms_db < -50.0:
            raise ValueError(f"参考音频{src_diag.warning}")
        if src_diag.duration_sec < 10.0:
            raise ValueError(f"参考音频仅 {src_diag.duration_sec:.1f} 秒，Gemini 要求 10–30 秒，请重新录制。")

        con_diag = inspect_wav_quality(consent_wav, min_duration_sec=2.5, max_duration_sec=15.0)
        if not con_diag.valid_wav:
            raise ValueError(f"授权声明无效：{con_diag.warning}")
        if con_diag.rms_db < -50.0:
            raise ValueError(f"授权声明{con_diag.warning}")
        if con_diag.duration_sec < 2.5:
            raise ValueError(f"授权声明仅 {con_diag.duration_sec:.1f} 秒，请完整清晰念出整句授权声明。")

        # Match official Gemini REST specification: omit optional `language_code` on primary attempt
        # (prevents 400 when consent language tag conflicts with spoken audio or schema validation),
        # and automatically fallback to ASCII display_name / explicit language_code if needed.
        user_name = (display_name or "我的音色").strip() or "我的音色"
        body, src_dur, con_dur = cls.build_create_voice_body(
            source_wav=source_wav,
            consent_wav=consent_wav,
            display_name=user_name,
            language_code=language_code,
            include_language_code=False,
        )
        LiveSubLogger.log(
            "MyVoice",
            f"POST /voices src={src_dur:.2f}s (rms={src_diag.rms_db:.1f}dB) "
            f"con={con_dur:.2f}s (rms={con_diag.rms_db:.1f}dB) lang_hint={language_code}",
        )

        headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
        async with httpx.AsyncClient(timeout=90.0) as client:
            resp = await client.post(f"{cls.BASE_URL}/voices", headers=headers, json=body)

            # Defensive retries for known 400 edge cases:
            if resp.status_code == 400:
                err_low = resp.text.lower()
                # Retry 1: if API asks for language_code explicitly
                if "language" in err_low and language_code:
                    LiveSubLogger.log("MyVoice", f"HTTP 400 mentioned language; retrying with language_code={language_code}")
                    body["voice"]["language_code"] = language_code
                    resp = await client.post(f"{cls.BASE_URL}/voices", headers=headers, json=body)
                # Retry 2: if non-ASCII display_name is rejected
                elif "display_name" in err_low and not user_name.isascii():
                    LiveSubLogger.log("MyVoice", "HTTP 400 mentioned display_name; retrying with ASCII display_name")
                    body["voice"]["display_name"] = "LiveSub Replicated Voice"
                    resp = await client.post(f"{cls.BASE_URL}/voices", headers=headers, json=body)

            if not (200 <= resp.status_code < 300):
                raw_msg = cls._extract_error(resp)
                LiveSubLogger.log("MyVoice", f"POST /voices HTTP {resp.status_code}: {raw_msg}")
                raise RuntimeError(cls.format_voice_error(resp.status_code, raw_msg))
            data = resp.json()

        for obj in (
            data,
            data.get("voice") or {},
            data.get("replicated_voice") or {},
            data.get("replicatedVoice") or {},
        ):
            if isinstance(obj, dict):
                vid = obj.get("id")
                if isinstance(vid, str) and vid:
                    return ReplicatedVoice(id=vid, display_name=user_name)
                name = obj.get("name")
                if isinstance(name, str) and "voice" in name:
                    return ReplicatedVoice(
                        id=name.split("/")[-1],
                        display_name=user_name,
                    )
        raise RuntimeError(f"无法解析服务器返回：{list(data.keys())}")

    @classmethod
    async def list_replicated_voices(cls, api_key: str) -> List[ReplicatedVoice]:
        import httpx

        key = api_key.strip()
        if not key:
            raise ValueError("请先填写 Gemini API Key。")
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{cls.BASE_URL}/voices",
                params={"type": "replicated"},
                headers={"x-goog-api-key": key},
            )
            if not (200 <= resp.status_code < 300):
                raise RuntimeError(f"读取 Gemini 云端音色失败（HTTP {resp.status_code}）：{cls._extract_error(resp)}")
            data = resp.json()
        out: List[ReplicatedVoice] = []
        for item in data.get("voices") or []:
            if isinstance(item, dict):
                vid = str(item.get("id") or "")
                if not vid and isinstance(item.get("name"), str):
                    vid = item["name"].split("/")[-1]
                if vid:
                    out.append(ReplicatedVoice(id=vid, display_name=str(item.get("display_name") or vid)))
        return out

    @classmethod
    async def delete_voice(cls, api_key: str, voice_id: str) -> None:
        import httpx

        key = api_key.strip()
        if not key or not voice_id:
            return
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.delete(
                f"{cls.BASE_URL}/voices/{voice_id}",
                headers={"x-goog-api-key": key},
            )
            if resp.status_code not in (200, 204, 404):
                raise RuntimeError(f"删除音色失败（{resp.status_code}）：{cls._extract_error(resp)}")

    @classmethod
    async def synthesize(
        cls,
        api_key: str,
        voice_id: str,
        text: str,
        language_code: str = "en-US",
        style: str = "clear, natural, concise spoken English",
    ) -> Tuple[bytes, bool]:
        """Returns `(audio_bytes, is_wav)`. Includes `speech_config.language` lock against cross-lingual drift."""
        import httpx

        key = api_key.strip()
        if not key:
            raise ValueError("Missing Gemini API key")

        speech_entry: Dict[str, Any] = {"voice": voice_id}
        if language_code:
            speech_entry["language"] = language_code

        payload: Dict[str, Any] = {
            "model": cls.TTS_MODEL,
            "input": [
                {
                    "type": "user_input",
                    "content": [
                        {
                            "type": "text",
                            "text": text,
                            "annotations": [{"type": "speech_metadata", "style": style}],
                        }
                    ],
                }
            ],
            "response_format": {"type": "audio"},
            "generation_config": {"speech_config": [speech_entry]},
        }

        async with httpx.AsyncClient(timeout=45.0) as client:
            resp = await client.post(
                f"{cls.BASE_URL}/interactions",
                headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                json=payload,
            )
            if resp.status_code == 400 and "language" in resp.text.lower() and language_code:
                payload["generation_config"] = {"speech_config": [{"voice": voice_id}]}
                resp = await client.post(
                    f"{cls.BASE_URL}/interactions",
                    headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                    json=payload,
                )
            if not (200 <= resp.status_code < 300):
                raise RuntimeError(f"HTTP {resp.status_code}: {cls._extract_error(resp)}")
            data = resp.json()

        b64 = cls.find_last_audio_data(data)
        if not b64:
            raise RuntimeError("返回中未找到音频数据")
        audio = base64.b64decode(b64)
        is_wav = len(audio) > 12 and audio[:4] == b"RIFF"
        return audio, is_wav

    @staticmethod
    def find_last_audio_data(node: Any) -> Optional[str]:
        found: Optional[str] = None

        def walk(n: Any) -> None:
            nonlocal found
            if isinstance(n, dict):
                if n.get("type") == "audio" and isinstance(n.get("data"), str) and n["data"]:
                    found = n["data"]
                oa = n.get("output_audio") or n.get("outputAudio")
                if isinstance(oa, dict) and isinstance(oa.get("data"), str) and oa["data"] and found is None:
                    found = oa["data"]
                for v in n.values():
                    walk(v)
            elif isinstance(n, list):
                for item in n:
                    walk(item)

        walk(node)
        return found

    @staticmethod
    def audio_duration_seconds(audio_bytes: bytes, is_wav: bool) -> float:
        if is_wav:
            dur = wav_duration_seconds(audio_bytes)
            if dur is not None:
                return dur
        return len(audio_bytes) / (24_000.0 * 2.0)

    @staticmethod
    def _extract_error(resp: Any) -> str:
        try:
            obj = resp.json()
            if isinstance(obj, dict) and isinstance(obj.get("error"), dict):
                msg = obj["error"].get("message")
                if isinstance(msg, str):
                    return msg
        except Exception:
            pass
        return resp.text[:300]
