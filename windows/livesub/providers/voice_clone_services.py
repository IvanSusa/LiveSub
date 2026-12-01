"""Multi-provider voice cloning & cloned-voice TTS synthesis services:
- Alibaba Cloud DashScope / Qwen (`qwen-voice-enrollment` via Base64 Data URI + `qwen3-tts-vc-realtime` WS / HTTP)
- ElevenLabs Instant Voice Cloning (`/v1/voices/add` + `/v1/text-to-speech/{id}`)
- Unified VoiceCloneResult model shared with GeminiVoiceService.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from livesub.core.audio_dsp import inspect_wav_quality, prepare_wav_for_voice_upload
from livesub.core.logger import LiveSubLogger


@dataclass(frozen=True)
class ClonedVoiceInfo:
    provider: str
    voice_id: str
    display_name: str
    model: str = ""
    extra_note: str = ""


def _safe_ascii_prefix(name: str, fallback: str = "livesub") -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "", name or "").lower()
    if not cleaned:
        cleaned = fallback
    return cleaned[:10]


class QwenVoiceCloneService:
    """Alibaba Cloud Model Studio (DashScope) Qwen Voice Cloning (`qwen-voice-enrollment`).
    Accepts local WAV directly as a Base64 Data URI — NO public URL and NO consent statement needed!
    """

    DEFAULT_TARGET_MODEL = "qwen3-tts-vc-realtime"
    RECOMMENDED_MODELS = [
        ("qwen3-tts-vc-realtime", "★ 推荐 · 超低延迟实时流式复刻"),
        ("qwen3-tts-vc-2026-01-22", "Qwen3-TTS-VC 标准版"),
        ("cosyvoice-v3-plus", "CosyVoice v3 Plus（高拟真）"),
        ("cosyvoice-v3-flash", "CosyVoice v3 Flash（快速）"),
    ]

    @staticmethod
    def customization_url(region: str = "cn-beijing", workspace_id: str = "") -> str:
        ws = (workspace_id or "").strip()
        reg = (region or "cn-beijing").strip()
        if ws:
            return f"https://{ws}.{reg}.maas.aliyuncs.com/api/v1/services/audio/tts/customization"
        if reg == "ap-southeast-1":
            return "https://dashscope-intl.aliyuncs.com/api/v1/services/audio/tts/customization"
        return "https://dashscope.aliyuncs.com/api/v1/services/audio/tts/customization"

    @staticmethod
    def realtime_ws_url(model: str, region: str = "cn-beijing", workspace_id: str = "") -> str:
        ws = (workspace_id or "").strip()
        reg = (region or "cn-beijing").strip()
        qs = urlencode({"model": model or QwenVoiceCloneService.DEFAULT_TARGET_MODEL})
        if ws:
            return f"wss://{ws}.{reg}.maas.aliyuncs.com/api-ws/v1/realtime?{qs}"
        if reg == "ap-southeast-1":
            return f"wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime?{qs}"
        return f"wss://dashscope.aliyuncs.com/api-ws/v1/realtime?{qs}"

    @staticmethod
    def http_tts_url(region: str = "cn-beijing", workspace_id: str = "") -> str:
        ws = (workspace_id or "").strip()
        reg = (region or "cn-beijing").strip()
        if ws:
            return f"https://{ws}.{reg}.maas.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
        if reg == "ap-southeast-1":
            return "https://dashscope-intl.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"
        return "https://dashscope.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"

    @classmethod
    def build_create_payload(
        cls,
        wav_bytes: bytes,
        display_name: str = "myvoice",
        target_model: str = DEFAULT_TARGET_MODEL,
        language_hint: str = "zh",
    ) -> Dict[str, Any]:
        prep = prepare_wav_for_voice_upload(wav_bytes, trim_silence=True, max_duration_sec=25.0)
        b64 = base64.b64encode(prep).decode("ascii")
        prefix = _safe_ascii_prefix(display_name, fallback="livesub")
        return {
            "model": "qwen-voice-enrollment",
            "input": {
                "action": "create",
                "target_model": target_model or cls.DEFAULT_TARGET_MODEL,
                "preferred_name": prefix,
                "audio": {
                    "data": f"data:audio/wav;base64,{b64}",
                },
                "language": language_hint or "zh",
            },
        }

    @classmethod
    async def create_voice(
        cls,
        api_key: str,
        source_wav: bytes,
        display_name: str = "我的千问音色",
        target_model: str = DEFAULT_TARGET_MODEL,
        region: str = "cn-beijing",
        workspace_id: str = "",
        language_hint: str = "zh",
    ) -> ClonedVoiceInfo:
        import httpx

        key = api_key.strip()
        if not key:
            raise ValueError("请先填写阿里云百炼 DashScope API Key。")

        diag = inspect_wav_quality(source_wav, min_duration_sec=5.0, max_duration_sec=30.0)
        if not diag.valid_wav:
            raise ValueError(diag.warning or "参考音频格式无效。")
        if diag.rms_db < -50.0:
            raise ValueError(diag.warning or "录音音量过低，请靠近麦克风重新录制。")
        if diag.duration_sec < 5.0:
            raise ValueError(f"参考音频仅 {diag.duration_sec:.1f} 秒，阿里云千问声音复刻建议 10–25 秒清晰人声。")

        model_id = (target_model or cls.DEFAULT_TARGET_MODEL).strip()
        payload = cls.build_create_payload(
            wav_bytes=source_wav,
            display_name=display_name,
            target_model=model_id,
            language_hint=language_hint,
        )
        url = cls.customization_url(region=region, workspace_id=workspace_id)
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(url, headers=headers, json=payload)
            # Some DashScope revisions do not accept `language` inside `input` -> retry cleanly without it
            if resp.status_code == 400 and "language" in resp.text.lower():
                payload["input"].pop("language", None)
                resp = await client.post(url, headers=headers, json=payload)

            if not (200 <= resp.status_code < 300):
                msg = cls._extract_error(resp)
                LiveSubLogger.log("QwenVoiceClone", f"POST {url} HTTP {resp.status_code}: {msg}")
                raise RuntimeError(cls._format_friendly_error(resp.status_code, msg, model_id))
            data = resp.json()

        out = data.get("output") if isinstance(data, dict) else {}
        voice_id = ""
        if isinstance(out, dict):
            voice_id = str(out.get("voice") or out.get("voice_id") or "")
        if not voice_id and isinstance(data, dict):
            voice_id = str(data.get("voice") or data.get("voice_id") or "")
        if not voice_id:
            raise RuntimeError(f"阿里云百炼未返回 voice ID：{list(data.keys()) if isinstance(data, dict) else data}")

        return ClonedVoiceInfo(
            provider="qwen",
            voice_id=voice_id,
            display_name=display_name.strip() or "我的千问音色",
            model=model_id,
        )

    @classmethod
    async def list_voices(
        cls,
        api_key: str,
        region: str = "cn-beijing",
        workspace_id: str = "",
    ) -> List[ClonedVoiceInfo]:
        import httpx

        key = api_key.strip()
        if not key:
            raise ValueError("请先填写阿里云百炼 DashScope API Key。")
        url = cls.customization_url(region=region, workspace_id=workspace_id)
        payload = {"model": "qwen-voice-enrollment", "input": {"action": "list", "page_size": 50, "page_index": 0}}
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
            )
            if not (200 <= resp.status_code < 300):
                raise RuntimeError(f"获取千问音色列表失败（HTTP {resp.status_code}）：{cls._extract_error(resp)}")
            data = resp.json()

        out = data.get("output") if isinstance(data, dict) else {}
        items = out.get("voices") or out.get("voice_list") or [] if isinstance(out, dict) else []
        voices: List[ClonedVoiceInfo] = []
        for item in items:
            if isinstance(item, dict):
                vid = str(item.get("voice") or item.get("voice_id") or "")
                if vid:
                    voices.append(
                        ClonedVoiceInfo(
                            provider="qwen",
                            voice_id=vid,
                            display_name=str(item.get("preferred_name") or vid),
                            model=str(item.get("target_model") or cls.DEFAULT_TARGET_MODEL),
                        )
                    )
        return voices

    @classmethod
    async def delete_voice(
        cls,
        api_key: str,
        voice_id: str,
        region: str = "cn-beijing",
        workspace_id: str = "",
    ) -> None:
        import httpx

        key = api_key.strip()
        if not key or not voice_id:
            return
        url = cls.customization_url(region=region, workspace_id=workspace_id)
        payload = {"model": "qwen-voice-enrollment", "input": {"action": "delete", "voice": voice_id}}
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json=payload,
            )
            if resp.status_code not in (200, 204, 404):
                raise RuntimeError(f"删除千问音色失败（HTTP {resp.status_code}）：{cls._extract_error(resp)}")

    @classmethod
    async def synthesize(
        cls,
        api_key: str,
        voice_id: str,
        text: str,
        model: str = DEFAULT_TARGET_MODEL,
        region: str = "cn-beijing",
        workspace_id: str = "",
    ) -> Tuple[bytes, bool]:
        """Synthesizes `text` using a Qwen cloned voice. Returns `(audio_bytes, is_wav)`.
        Uses low-latency `qwen3-tts-vc-realtime` WebSocket for realtime models, or HTTP multimodal-generation otherwise.
        """
        key = api_key.strip()
        if not key or not voice_id:
            raise ValueError("Missing DashScope API key or Qwen cloned voice ID")

        target_model = (model or cls.DEFAULT_TARGET_MODEL).strip()
        if "realtime" in target_model.lower():
            return await cls._synthesize_realtime_ws(
                api_key=key,
                voice_id=voice_id,
                text=text,
                model=target_model,
                region=region,
                workspace_id=workspace_id,
            )
        return await cls._synthesize_http(
            api_key=key,
            voice_id=voice_id,
            text=text,
            model=target_model,
            region=region,
            workspace_id=workspace_id,
        )

    @classmethod
    async def _synthesize_realtime_ws(
        cls,
        api_key: str,
        voice_id: str,
        text: str,
        model: str,
        region: str,
        workspace_id: str,
    ) -> Tuple[bytes, bool]:
        import websockets

        url = cls.realtime_ws_url(model=model, region=region, workspace_id=workspace_id)
        pcm_chunks: List[bytes] = []
        async with websockets.connect(
            url,
            additional_headers={"Authorization": f"Bearer {api_key}"},
            open_timeout=12,
            max_size=8 * 1024 * 1024,
        ) as ws:
            await ws.send(
                json.dumps(
                    {
                        "event_id": f"evt_{uuid.uuid4().hex[:10]}",
                        "type": "session.update",
                        "session": {
                            "voice": voice_id,
                            "mode": "commit",
                            "response_format": "pcm",
                            "sample_rate": 24000,
                        },
                    },
                    ensure_ascii=False,
                )
            )
            await ws.send(
                json.dumps(
                    {
                        "event_id": f"txt_{uuid.uuid4().hex[:10]}",
                        "type": "input_text_buffer.append",
                        "text": text,
                    },
                    ensure_ascii=False,
                )
            )
            await ws.send(
                json.dumps(
                    {
                        "event_id": f"cmt_{uuid.uuid4().hex[:10]}",
                        "type": "input_text_buffer.commit",
                    }
                )
            )
            await ws.send(
                json.dumps(
                    {
                        "event_id": f"fin_{uuid.uuid4().hex[:10]}",
                        "type": "session.finish",
                    }
                )
            )

            while True:
                raw = await asyncio.wait_for(ws.recv(), timeout=20.0)
                text_raw = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
                evt = json.loads(text_raw)
                etype = str(evt.get("type") or "")
                if etype in ("response.audio.delta", "response.output_audio.delta"):
                    b64 = evt.get("delta") or ""
                    if b64:
                        pcm_chunks.append(base64.b64decode(b64))
                elif etype in ("response.done", "session.finished"):
                    if pcm_chunks or etype == "session.finished":
                        break
                elif etype == "error":
                    err = evt.get("error")
                    msg = err.get("message") if isinstance(err, dict) else str(err or evt)
                    raise RuntimeError(f"千问复刻语音合成失败：{msg}")

        pcm = b"".join(pcm_chunks)
        if not pcm:
            raise RuntimeError("千问复刻语音未返回音频数据")
        return pcm, False

    @classmethod
    async def _synthesize_http(
        cls,
        api_key: str,
        voice_id: str,
        text: str,
        model: str,
        region: str,
        workspace_id: str,
    ) -> Tuple[bytes, bool]:
        import httpx

        url = cls.http_tts_url(region=region, workspace_id=workspace_id)
        payload = {
            "model": model,
            "input": {"text": text, "voice": voice_id},
            "parameters": {"voice": voice_id, "format": "wav", "sample_rate": 24000},
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=payload,
            )
            if not (200 <= resp.status_code < 300):
                raise RuntimeError(f"HTTP {resp.status_code}: {cls._extract_error(resp)}")
            data = resp.json()
            out = data.get("output") or {}
            audio_obj = out.get("audio") if isinstance(out, dict) else None
            if isinstance(audio_obj, dict):
                if audio_obj.get("data"):
                    raw = base64.b64decode(audio_obj["data"])
                    return raw, (len(raw) > 12 and raw[:4] == b"RIFF")
                if audio_obj.get("url"):
                    dl = await client.get(str(audio_obj["url"]))
                    if 200 <= dl.status_code < 300:
                        raw = dl.content
                        return raw, (len(raw) > 12 and raw[:4] == b"RIFF")
        raise RuntimeError("千问 HTTP TTS 响应中未找到音频数据")

    @staticmethod
    def _extract_error(resp: Any) -> str:
        try:
            obj = resp.json()
            if isinstance(obj, dict):
                if obj.get("message"):
                    return f"{obj.get('code', '')}: {obj['message']}".strip(": ")
                err = obj.get("error")
                if isinstance(err, dict) and err.get("message"):
                    return str(err["message"])
        except Exception:
            pass
        return resp.text[:300]

    @staticmethod
    def _format_friendly_error(status: int, raw_msg: str, target_model: str) -> str:
        low = raw_msg.lower()
        if status in (401, 403) or "invalidapikey" in low or "accessdenied" in low:
            return f"阿里云百炼鉴权/权限不足（HTTP {status}）：{raw_msg}\n提示：请核对 DashScope API Key，并在百炼控制台开通「声音复刻 / {target_model}」权限（注意北京与新加坡节点的 Key 不互通）。"
        if status == 400:
            return f"阿里云百炼参数/音频校验未通过（HTTP 400）：{raw_msg}\n建议：① 确认参考音频为 10–25 秒清晰人声（无背景音乐）；② 检查接入地域与目标模型（{target_model}）是否已在控制台开通。"
        return f"阿里云千问音色创建失败（HTTP {status}）：{raw_msg}"


class ElevenLabsVoiceCloneService:
    """ElevenLabs Instant Voice Cloning (`/v1/voices/add`) & 24kHz PCM TTS synthesis."""

    BASE_URL = "https://api.elevenlabs.io/v1"
    DEFAULT_MODEL = "eleven_flash_v2_5"

    @classmethod
    async def create_voice(
        cls,
        api_key: str,
        source_wav: bytes,
        display_name: str = "LiveSub Voice",
    ) -> ClonedVoiceInfo:
        import httpx

        key = api_key.strip()
        if not key:
            raise ValueError("请先填写 ElevenLabs API Key。")
        diag = inspect_wav_quality(source_wav, min_duration_sec=5.0, max_duration_sec=60.0)
        if not diag.valid_wav:
            raise ValueError(diag.warning or "参考音频格式无效。")
        if diag.rms_db < -50.0:
            raise ValueError(diag.warning or "录音音量过低，请重录。")

        prep = prepare_wav_for_voice_upload(source_wav, trim_silence=True, max_duration_sec=30.0)
        async with httpx.AsyncClient(timeout=60.0) as client:
            resp = await client.post(
                f"{cls.BASE_URL}/voices/add",
                headers={"xi-api-key": key},
                data={"name": display_name.strip() or "LiveSub Voice", "remove_background_noise": "true"},
                files={"files": ("reference.wav", prep, "audio/wav")},
            )
            if not (200 <= resp.status_code < 300):
                raise RuntimeError(f"ElevenLabs 创建音色失败（HTTP {resp.status_code}）：{resp.text[:300]}")
            data = resp.json()
        vid = str(data.get("voice_id") or "")
        if not vid:
            raise RuntimeError(f"ElevenLabs 未返回 voice_id：{data}")
        return ClonedVoiceInfo(
            provider="elevenlabs",
            voice_id=vid,
            display_name=display_name.strip() or "LiveSub Voice",
            model=cls.DEFAULT_MODEL,
        )

    @classmethod
    async def list_voices(cls, api_key: str) -> List[ClonedVoiceInfo]:
        import httpx

        key = api_key.strip()
        if not key:
            raise ValueError("请先填写 ElevenLabs API Key。")
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(f"{cls.BASE_URL}/voices", headers={"xi-api-key": key})
            if not (200 <= resp.status_code < 300):
                raise RuntimeError(f"获取 ElevenLabs 音色列表失败（HTTP {resp.status_code}）：{resp.text[:250]}")
            items = resp.json().get("voices") or []
        out: List[ClonedVoiceInfo] = []
        for v in items:
            if isinstance(v, dict) and v.get("voice_id"):
                cat = str(v.get("category") or "")
                out.append(
                    ClonedVoiceInfo(
                        provider="elevenlabs",
                        voice_id=str(v["voice_id"]),
                        display_name=str(v.get("name") or v["voice_id"]),
                        model=cls.DEFAULT_MODEL,
                        extra_note=cat,
                    )
                )
        # Put cloned voices first
        out.sort(key=lambda x: (0 if x.extra_note == "cloned" else 1, x.display_name.lower()))
        return out

    @classmethod
    async def delete_voice(cls, api_key: str, voice_id: str) -> None:
        import httpx

        key = api_key.strip()
        if not key or not voice_id:
            return
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.delete(f"{cls.BASE_URL}/voices/{voice_id}", headers={"xi-api-key": key})
            if resp.status_code not in (200, 204, 404):
                raise RuntimeError(f"删除 ElevenLabs 音色失败（HTTP {resp.status_code}）：{resp.text[:250]}")

    @classmethod
    async def synthesize(
        cls,
        api_key: str,
        voice_id: str,
        text: str,
        model: str = DEFAULT_MODEL,
    ) -> Tuple[bytes, bool]:
        import httpx

        key = api_key.strip()
        if not key or not voice_id:
            raise ValueError("Missing ElevenLabs API key or voice_id")
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                f"{cls.BASE_URL}/text-to-speech/{voice_id}",
                params={"output_format": "pcm_24000"},
                headers={"xi-api-key": key, "Content-Type": "application/json"},
                json={"text": text, "model_id": (model or cls.DEFAULT_MODEL).strip()},
            )
            if not (200 <= resp.status_code < 300):
                raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:250]}")
            return resp.content, False
