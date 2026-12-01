"""Data models, supported languages, pluggable provider configs, recommended model catalog,
and persistent settings.
"""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional


class SpeakerTrack(str, Enum):
    REMOTE = "remote"
    LOCAL = "local"

    @property
    def display_name(self) -> str:
        return "对方" if self is SpeakerTrack.REMOTE else "我"


class ProviderID(str, Enum):
    GEMINI = "gemini"
    QWEN = "qwen"
    OPENAI = "openai"
    DOUBAO = "doubao"
    CUSTOM_REALTIME = "custom_realtime"

    @property
    def display_name(self) -> str:
        return {
            ProviderID.GEMINI: "Google Gemini Live Translate",
            ProviderID.QWEN: "阿里云百炼 · 通义千问 LiveTranslate",
            ProviderID.OPENAI: "OpenAI Realtime (gpt-realtime-translate)",
            ProviderID.DOUBAO: "火山引擎 · 豆包同声传译 2.0",
            ProviderID.CUSTOM_REALTIME: "自定义 OpenAI-Realtime 兼容接口",
        }[self]

    @property
    def short_label(self) -> str:
        return {
            ProviderID.GEMINI: "Gemini",
            ProviderID.QWEN: "千问 Qwen",
            ProviderID.OPENAI: "OpenAI",
            ProviderID.DOUBAO: "豆包 2.0",
            ProviderID.CUSTOM_REALTIME: "自定义",
        }[self]


class VoiceCloneProviderID(str, Enum):
    GEMINI = "gemini"
    QWEN = "qwen"
    ELEVENLABS = "elevenlabs"
    CUSTOM = "custom"

    @property
    def display_name(self) -> str:
        return {
            VoiceCloneProviderID.GEMINI: "Google Gemini 声音复刻 (gemini-3.8-flash-tts)",
            VoiceCloneProviderID.QWEN: "阿里云百炼 · 通义千问声音复刻 (国内直连 · 免授权语句)",
            VoiceCloneProviderID.ELEVENLABS: "ElevenLabs Instant Voice Cloning (多语种高拟真)",
            VoiceCloneProviderID.CUSTOM: "自定义 OpenAI 兼容克隆音色 (Cartesia / Fish Audio 等)",
        }[self]

    @property
    def short_label(self) -> str:
        return {
            VoiceCloneProviderID.GEMINI: "Gemini 复刻",
            VoiceCloneProviderID.QWEN: "阿里云千问复刻",
            VoiceCloneProviderID.ELEVENLABS: "ElevenLabs",
            VoiceCloneProviderID.CUSTOM: "自定义克隆",
        }[self]


class LocalTTSEngineMode(str, Enum):
    PROVIDER_NATIVE = "provider_native"
    GEMINI_MY_VOICE = "gemini_my_voice"  # Kept value for backwards config compatibility; routes via voice_clone_provider
    WINDOWS_SYSTEM = "windows_system"
    CUSTOM_OPENAI_TTS = "custom_openai_tts"

    @property
    def display_name(self) -> str:
        return {
            LocalTTSEngineMode.PROVIDER_NATIVE: "当前同传模型原生语音（推荐，超低延迟）",
            LocalTTSEngineMode.GEMINI_MY_VOICE: "我的复刻音色（支持 Gemini / 阿里云千问 / ElevenLabs）",
            LocalTTSEngineMode.WINDOWS_SYSTEM: "Windows 本地离线系统语音（SAPI5）",
            LocalTTSEngineMode.CUSTOM_OPENAI_TTS: "自定义 OpenAI 兼容 TTS（/v1/audio/speech）",
        }[self]

    @property
    def short_label(self) -> str:
        return {
            LocalTTSEngineMode.PROVIDER_NATIVE: "原生语音",
            LocalTTSEngineMode.GEMINI_MY_VOICE: "我的音色",
            LocalTTSEngineMode.WINDOWS_SYSTEM: "Win本地",
            LocalTTSEngineMode.CUSTOM_OPENAI_TTS: "自定义TTS",
        }[self]


class DuplexMode(str, Enum):
    SMART_TURN_TAKING = "smart_turn_taking"
    CONTINUOUS_HEADPHONES = "continuous_headphones"
    HALF_DUPLEX_MUTE = "half_duplex_mute"

    @property
    def display_name(self) -> str:
        return {
            DuplexMode.SMART_TURN_TAKING: "智能轮流 + 随时插话（推荐，外放不循环）",
            DuplexMode.CONTINUOUS_HEADPHONES: "持续同传（戴耳机推荐，不停说连续译）",
            DuplexMode.HALF_DUPLEX_MUTE: "严格半双工（播报期间完全静音麦克风）",
        }[self]


class SubtitleDisplayMode(str, Enum):
    BILINGUAL_TRANSLATION_FIRST = "bilingual_translation_first"
    BILINGUAL_ORIGINAL_FIRST = "bilingual_original_first"
    TRANSLATION_ONLY = "translation_only"

    @property
    def display_name(self) -> str:
        return {
            SubtitleDisplayMode.BILINGUAL_TRANSLATION_FIRST: "双语（译文优先）",
            SubtitleDisplayMode.BILINGUAL_ORIGINAL_FIRST: "双语（原文优先）",
            SubtitleDisplayMode.TRANSLATION_ONLY: "仅显示译文",
        }[self]


@dataclass(frozen=True)
class ModelRecommendation:
    model_id: str
    badge: str
    note: str
    recommended: bool = False


RECOMMENDED_MODELS: Dict[str, List[ModelRecommendation]] = {
    ProviderID.GEMINI.value: [
        ModelRecommendation(
            "gemini-3.5-live-translate-preview",
            "★ 推荐 · 实时同传",
            "官方原生双向实时同传，70+ 语种，低延迟（~0.4s）",
            recommended=True,
        ),
        ModelRecommendation(
            "gemini-3.8-live",
            "实时语音",
            "Gemini 3.8 Live 实时多模态语音模型",
        ),
        ModelRecommendation(
            "gemini-3.1-flash-live-preview",
            "轻量快速",
            "Gemini 3.1 Flash Live 实时语音备选",
        ),
        ModelRecommendation(
            "gemini-2.5-flash-native-audio-preview-12-2025",
            "兼容备选",
            "Gemini 2.5 Flash 原生音频兼容模型",
        ),
    ],
    ProviderID.QWEN.value: [
        ModelRecommendation(
            "qwen3.8-livetranslate-flash-realtime",
            "★ 推荐 · 国内直连",
            "北京/新加坡节点直连，原生免费实时克隆本人声音",
            recommended=True,
        ),
        ModelRecommendation(
            "qwen3.5-livetranslate-flash-realtime",
            "稳定备选",
            "Qwen 3.5 实时同传，低延迟稳定版",
        ),
        ModelRecommendation(
            "qwen3-livetranslate-flash-realtime",
            "经典版",
            "Qwen 3 实时同传基础版",
        ),
        ModelRecommendation(
            "qwen-omni-turbo-realtime",
            "全模态备选",
            "通义全模态实时语音备选模型",
        ),
    ],
    ProviderID.OPENAI.value: [
        ModelRecommendation(
            "gpt-realtime-translate",
            "★ 推荐 · 专用同传",
            "OpenAI 专用实时翻译模型，句法准确、延迟低",
            recommended=True,
        ),
        ModelRecommendation(
            "gpt-realtime-2",
            "通用语音 2.0",
            "OpenAI 通用实时语音 2.0（同传指令模式）",
        ),
        ModelRecommendation(
            "gpt-realtime",
            "标准版",
            "OpenAI 通用实时语音标准版",
        ),
        ModelRecommendation(
            "gpt-4o-realtime-preview",
            "兼容备选",
            "GPT-4o Realtime 兼容旧版网关/中转",
        ),
    ],
    ProviderID.DOUBAO.value: [
        ModelRecommendation(
            "volc.service_type.10053",
            "★ 推荐 · 同传 2.0",
            "火山引擎豆包同声传译 2.0，国内直连 + 跨语种同音色迁移",
            recommended=True,
        ),
        ModelRecommendation(
            "volc.service_type.10054",
            "扩展资源",
            "控制台若分配独立同传资源 ID 可选或手动填写",
        ),
    ],
    ProviderID.CUSTOM_REALTIME.value: [
        ModelRecommendation(
            "gpt-realtime-translate",
            "★ 推荐模板",
            "适用于 OpenAI 兼容中转网关 / Azure OpenAI",
            recommended=True,
        ),
        ModelRecommendation(
            "eleven-realtime-v1",
            "ElevenLabs",
            "ElevenLabs Realtime 兼容接口示例",
        ),
        ModelRecommendation(
            "qwen3.8-livetranslate-flash-realtime",
            "千问网关",
            "自建或代理网关转发千问实时模型",
        ),
    ],
}


def get_recommended_models(provider_id: str) -> List[ModelRecommendation]:
    return list(RECOMMENDED_MODELS.get(provider_id, []))


def get_default_recommended_model(provider_id: str) -> Optional[ModelRecommendation]:
    models = RECOMMENDED_MODELS.get(provider_id, [])
    for m in models:
        if m.recommended:
            return m
    return models[0] if models else None


def extract_clean_model_id(raw_text: str) -> str:
    """Strips UI recommendation tags like ' · ★ 推荐' if a display label was entered or copied."""
    text = (raw_text or "").strip()
    if not text:
        return ""
    for sep in ("  [", " · ", " — ", " (", " ★"):
        if sep in text:
            text = text.split(sep, 1)[0].strip()
    return text


@dataclass(frozen=True)
class LanguageSpec:
    code: str            # Canonical BCP-47 for Gemini (e.g. "zh-Hans", "en")
    display_name: str
    short_label: str
    tts_bcp47: str       # e.g. "zh-CN", "en-US"
    iso_short: str       # 2-letter code for Qwen / OpenAI / Doubao (e.g. "zh", "en")


SUPPORTED_LANGUAGES: List[LanguageSpec] = [
    LanguageSpec("zh-Hans", "简体中文", "中(简)", "zh-CN", "zh"),
    LanguageSpec("zh-Hant", "繁體中文", "中(繁)", "zh-TW", "zh"),
    LanguageSpec("en", "English", "EN", "en-US", "en"),
    LanguageSpec("ja", "日本語", "日", "ja-JP", "ja"),
    LanguageSpec("ko", "한국어", "韩", "ko-KR", "ko"),
    LanguageSpec("fr", "Français", "FR", "fr-FR", "fr"),
    LanguageSpec("de", "Deutsch", "DE", "de-DE", "de"),
    LanguageSpec("es", "Español", "ES", "es-ES", "es"),
    LanguageSpec("pt-BR", "Português", "PT", "pt-BR", "pt"),
    LanguageSpec("ru", "Русский", "RU", "ru-RU", "ru"),
    LanguageSpec("it", "Italiano", "IT", "it-IT", "it"),
    LanguageSpec("vi", "Tiếng Việt", "VI", "vi-VN", "vi"),
    LanguageSpec("th", "ไทย", "TH", "th-TH", "th"),
    LanguageSpec("ar", "العربية", "AR", "ar-XA", "ar"),
    LanguageSpec("hi", "हिन्दी", "HI", "hi-IN", "hi"),
]

LANGUAGE_BY_CODE: Dict[str, LanguageSpec] = {lang.code: lang for lang in SUPPORTED_LANGUAGES}


def get_language(code: str) -> LanguageSpec:
    return LANGUAGE_BY_CODE.get(code, SUPPORTED_LANGUAGES[2])  # default English


class TrackConnectionState(str, Enum):
    IDLE = "idle"
    CONNECTING = "connecting"
    LIVE = "live"
    RECONNECTING = "reconnecting"
    ERROR = "error"


@dataclass
class SubtitleSegment:
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    speaker: SpeakerTrack = SpeakerTrack.REMOTE
    speaker_id: str = "remote"
    speaker_label: str = "对方"
    timestamp: datetime = field(default_factory=datetime.now)
    original_text: str = ""
    translated_text: str = ""
    source_language_code: Optional[str] = None
    target_language_code: str = "zh-Hans"
    is_final: bool = False


@dataclass
class AudioDeviceInfo:
    id: str              # Stable identifier (device index/name signature)
    index: int           # PyAudio device index
    name: str
    channels: int
    default_sample_rate: int
    is_input: bool
    is_output: bool
    is_loopback: bool = False
    is_default: bool = False
    is_virtual: bool = False


@dataclass
class LiveSubConfig:
    # Active simultaneous translation provider (user-selectable!)
    provider: str = ProviderID.GEMINI.value

    # --- Per-provider credentials & endpoints (all preserved when switching!) ---
    # 1. Google Gemini
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-live-translate-preview"

    # 2. Alibaba Cloud DashScope / Qwen LiveTranslate
    qwen_api_key: str = ""
    qwen_model: str = "qwen3.8-livetranslate-flash-realtime"
    qwen_region: str = "cn-beijing"  # "cn-beijing" | "ap-southeast-1" | "custom"
    qwen_workspace_id: str = ""      # Optional workspace ID for workspace-scoped maas endpoint
    qwen_custom_ws_url: str = ""
    qwen_voice_clone_mode: str = "once"  # "once" | "always" | "never"
    qwen_voice: str = "Cherry"

    # 3. OpenAI Realtime API
    openai_api_key: str = ""
    openai_model: str = "gpt-realtime-translate"
    openai_ws_url: str = "wss://api.openai.com/v1/realtime"
    openai_voice: str = "alloy"

    # 4. ByteDance Volcano Engine (Doubao Simultaneous Interpretation 2.0)
    doubao_app_key: str = ""
    doubao_access_key: str = ""
    doubao_resource_id: str = "volc.service_type.10053"
    doubao_ws_url: str = "wss://openspeech.bytedance.com/api/v4/ast/v2/translate"
    doubao_mode: str = "s2s"  # "s2s" (speech+text) | "s2t" (text only)

    # 5. Custom OpenAI-Realtime-Compatible Provider (e.g. ElevenLabs Realtime / relay)
    custom_ws_url: str = ""
    custom_api_key: str = ""
    custom_model: str = ""
    custom_voice: str = ""
    custom_extra_headers_json: str = ""

    # --- Dual-track translation & audio capture ---
    remote_enabled: bool = True
    local_enabled: bool = True
    remote_target_language: str = "zh-Hans"
    local_target_language: str = "en"
    echo_target_language: bool = False
    glossary_prompt: str = ""

    # Windows WASAPI devices ("": system default WASAPI loopback / mic / output)
    remote_device_id: str = ""
    local_input_device_id: str = ""
    silence_gate_enabled: bool = True
    silence_threshold_db: float = -48.0

    # Remote translated audio playback (optional, off by default)
    play_remote_translated_audio: bool = False
    remote_audio_volume: float = 0.65

    # Local Chinese -> English real-time TTS output
    local_tts_enabled: bool = True
    local_tts_engine: str = LocalTTSEngineMode.PROVIDER_NATIVE.value
    local_tts_output_device_id: str = ""
    local_tts_volume: float = 0.90
    local_tts_speech_rate: float = 1.05
    local_tts_duplex_mode: str = DuplexMode.SMART_TURN_TAKING.value

    # Direct-to-Meeting Virtual Mic ("送入会议 / 入麦" + "原声直通" + 可选耳机耳返)
    meeting_mode_enabled: bool = False
    meeting_output_device_id: str = ""
    meeting_monitor_enabled: bool = False
    meeting_monitor_device_id: str = ""
    meeting_monitor_volume: float = 0.45
    meeting_passthrough_enabled: bool = False

    # Multi-provider Voice Replication ("我的复刻音色")
    voice_clone_provider: str = VoiceCloneProviderID.GEMINI.value
    my_voice_id: str = ""
    my_voice_name: str = ""
    consent_language: str = "zh-CN"

    # Alibaba Cloud DashScope / Qwen Voice Cloning (qwen-voice-enrollment)
    qwen_cloned_voice_id: str = ""
    qwen_cloned_voice_name: str = ""
    qwen_cloned_voice_model: str = "qwen3-tts-vc-realtime"

    # ElevenLabs Instant Voice Cloning
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = ""
    elevenlabs_voice_name: str = ""
    elevenlabs_model: str = "eleven_flash_v2_5"

    # Custom OpenAI-compatible TTS endpoint (e.g. ElevenLabs / Cartesia / OpenAI /v1/audio/speech)
    custom_tts_url: str = "https://api.openai.com/v1/audio/speech"
    custom_tts_api_key: str = ""
    custom_tts_model: str = "gpt-4o-mini-tts"
    custom_tts_voice: str = "alloy"

    # HUD appearance, geometry & onboarding
    display_mode: str = SubtitleDisplayMode.BILINGUAL_TRANSLATION_FIRST.value
    font_size: int = 18
    hud_opacity: float = 0.84
    max_visible_segments: int = 4
    hud_always_on_top: bool = True
    hud_locked: bool = False
    hud_geometry: Optional[List[int]] = None  # [x, y, w, h]
    onboarding_completed: bool = False

    def has_credentials_for(self, provider_id: Optional[str] = None) -> bool:
        pid = provider_id or self.provider
        if pid == ProviderID.GEMINI.value:
            return bool(self.gemini_api_key.strip())
        if pid == ProviderID.QWEN.value:
            return bool(self.qwen_api_key.strip())
        if pid == ProviderID.OPENAI.value:
            return bool(self.openai_api_key.strip())
        if pid == ProviderID.DOUBAO.value:
            return bool(self.doubao_app_key.strip() and self.doubao_access_key.strip())
        if pid == ProviderID.CUSTOM_REALTIME.value:
            return bool(self.custom_ws_url.strip() and self.custom_api_key.strip())
        return False

    def has_any_provider_credentials(self) -> bool:
        return any(self.has_credentials_for(p.value) for p in ProviderID)

    def missing_credentials_message(self, provider_id: Optional[str] = None) -> Optional[str]:
        pid = provider_id or self.provider
        if self.has_credentials_for(pid):
            return None
        if pid == ProviderID.GEMINI.value:
            return "尚未配置 Gemini API Key，请点击「⚙ 设置 → 模型与 API」填入。"
        if pid == ProviderID.QWEN.value:
            return "尚未配置阿里云百炼 DashScope API Key，请点击「⚙ 设置」填入。"
        if pid == ProviderID.OPENAI.value:
            return "尚未配置 OpenAI API Key，请点击「⚙ 设置」填入。"
        if pid == ProviderID.DOUBAO.value:
            return "尚未配置火山引擎 App Key 与 Access Key，请点击「⚙ 设置」填入。"
        if pid == ProviderID.CUSTOM_REALTIME.value:
            if not self.custom_ws_url.strip():
                return "尚未配置自定义 Realtime WSS 地址与 API Key，请点击「⚙ 设置」填入。"
            return "尚未配置自定义 Realtime API Key，请点击「⚙ 设置」填入。"
        return "尚未配置当前翻译引擎的 API 密钥，请点击「⚙ 设置」填入。"

    def active_cloned_voice_summary(self) -> tuple[str, str, str]:
        """Returns `(provider_id, voice_id, voice_name)` for the currently selected clone provider."""
        vp = self.voice_clone_provider
        if vp == VoiceCloneProviderID.QWEN.value:
            return vp, self.qwen_cloned_voice_id.strip(), self.qwen_cloned_voice_name.strip() or "千问复刻音色"
        if vp == VoiceCloneProviderID.ELEVENLABS.value:
            return vp, self.elevenlabs_voice_id.strip(), self.elevenlabs_voice_name.strip() or "ElevenLabs 音色"
        if vp == VoiceCloneProviderID.CUSTOM.value:
            return vp, self.custom_tts_voice.strip(), self.custom_tts_voice.strip() or "自定义音色"
        return VoiceCloneProviderID.GEMINI.value, self.my_voice_id.strip(), self.my_voice_name.strip() or "我的音色"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "LiveSubConfig":
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)


def get_app_data_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path.home() / "Library" / "Application Support"
    target = base / "LiveSub"
    target.mkdir(parents=True, exist_ok=True)
    return target


def get_voice_samples_dir() -> Path:
    d = get_app_data_dir() / "VoiceSamples"
    d.mkdir(parents=True, exist_ok=True)
    return d


class ConfigStore:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = path or (get_app_data_dir() / "config.json")

    def load(self) -> LiveSubConfig:
        cfg = LiveSubConfig()
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    cfg = LiveSubConfig.from_dict(raw)
            except Exception:
                pass

        # Environment variable fallbacks (never overwrite saved keys)
        if not cfg.gemini_api_key:
            cfg.gemini_api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
        if not cfg.qwen_api_key:
            cfg.qwen_api_key = os.environ.get("DASHSCOPE_API_KEY") or ""
        if not cfg.openai_api_key:
            cfg.openai_api_key = os.environ.get("OPENAI_API_KEY") or ""
        if not cfg.doubao_app_key:
            cfg.doubao_app_key = os.environ.get("DOUBAO_APP_KEY") or ""
        if not cfg.doubao_access_key:
            cfg.doubao_access_key = os.environ.get("DOUBAO_ACCESS_KEY") or ""
        if not cfg.elevenlabs_api_key:
            cfg.elevenlabs_api_key = os.environ.get("ELEVENLABS_API_KEY") or ""
        return cfg

    def save(self, cfg: LiveSubConfig) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)
