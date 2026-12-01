"""Live model list fetcher & curated recommendation merger for all 5 translation providers."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Dict, List, Tuple
from urllib.parse import urlparse

from livesub.core.logger import LiveSubLogger
from livesub.core.models import (
    LiveSubConfig,
    ModelRecommendation,
    ProviderID,
    get_recommended_models,
)


@dataclass(frozen=True)
class ModelOption:
    model_id: str
    label: str
    is_recommended: bool = False
    is_live_fetched: bool = False


def build_preset_options(provider_id: str) -> List[ModelOption]:
    """Returns curated recommended model options for a provider (no network required)."""
    out: List[ModelOption] = []
    for rec in get_recommended_models(provider_id):
        tag = f"  [{rec.badge}]" if rec.badge else ""
        out.append(ModelOption(model_id=rec.model_id, label=f"{rec.model_id}{tag}", is_recommended=rec.recommended))
    return out


def merge_fetched_models(provider_id: str, fetched_ids: List[str]) -> List[ModelOption]:
    """Merges live-fetched API model IDs with curated recommendations (recommended first, no duplicates)."""
    presets = get_recommended_models(provider_id)
    preset_map: Dict[str, ModelRecommendation] = {m.model_id: m for m in presets}
    seen = set()
    result: List[ModelOption] = []

    # 1. Recommended presets first (highlight if also confirmed by live API)
    fetched_set = set(fetched_ids)
    for rec in presets:
        seen.add(rec.model_id)
        in_live = rec.model_id in fetched_set
        suffix = f"  [{rec.badge}]" if rec.badge else ""
        result.append(
            ModelOption(
                model_id=rec.model_id,
                label=f"{rec.model_id}{suffix}",
                is_recommended=rec.recommended,
                is_live_fetched=in_live,
            )
        )

    # 2. Prioritize live-fetched models relevant to realtime/live/translate/audio
    def _relevance(mid: str) -> Tuple[int, str]:
        low = mid.lower()
        if any(k in low for k in ("livetranslate", "live-translate", "realtime-translate")):
            return (0, low)
        if any(k in low for k in ("realtime", "-live", "native-audio", "translate")):
            return (1, low)
        if any(k in low for k in ("tts", "audio", "speech", "omni")):
            return (2, low)
        return (3, low)

    extras = [m for m in fetched_ids if m and m not in seen and m not in preset_map]
    extras.sort(key=_relevance)
    for mid in extras:
        seen.add(mid)
        result.append(ModelOption(model_id=mid, label=mid, is_recommended=False, is_live_fetched=True))
    return result


def derive_models_http_url(ws_url: str, fallback: str = "https://api.openai.com/v1/models") -> str:
    """Derives an OpenAI-compatible HTTP `/v1/models` URL from a WebSocket URL."""
    raw = (ws_url or "").strip()
    if not raw:
        return fallback
    parsed = urlparse(raw)
    if not parsed.netloc:
        return fallback
    scheme = "https" if parsed.scheme in ("wss", "https", "") else "http"
    path = parsed.path or ""
    if "/v1/realtime" in path:
        base_path = path.split("/v1/realtime", 1)[0] + "/v1/models"
    elif "/realtime" in path:
        base_path = path.split("/realtime", 1)[0] + "/models"
    else:
        base_path = "/v1/models"
    return f"{scheme}://{parsed.netloc}{base_path}"


async def fetch_available_models(provider_id: str, config: LiveSubConfig) -> Tuple[bool, str, List[ModelOption]]:
    """Fetches live model list from the selected provider's API and merges with curated recommendations.
    Returns `(ok, status_message, model_options)`.
    """
    import httpx

    presets = build_preset_options(provider_id)

    try:
        if provider_id == ProviderID.GEMINI.value:
            key = config.gemini_api_key.strip()
            if not key:
                return False, "请先填写 Gemini API Key 后再读取在线模型列表（已加载内置推荐模型）。", presets
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(
                    "https://generativelanguage.googleapis.com/v1beta/models",
                    params={"pageSize": 200},
                    headers={"x-goog-api-key": key},
                )
            if not (200 <= resp.status_code < 300):
                return False, f"Gemini 模型列表读取失败（HTTP {resp.status_code}），已保留内置推荐列表。", presets
            models_raw = resp.json().get("models") or []
            ids: List[str] = []
            for item in models_raw:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("name") or "")
                mid = name.split("/", 1)[1] if name.startswith("models/") else name
                if not mid:
                    continue
                methods = item.get("supportedGenerationMethods") or []
                low = mid.lower()
                # Keep bidiGenerateContent / live / translate / audio models plus gemini-3* models
                if (
                    "bidiGenerateContent" in methods
                    or any(k in low for k in ("live", "translate", "audio", "tts"))
                ):
                    ids.append(mid)
            merged = merge_fetched_models(provider_id, ids)
            return True, f"已读取 Gemini 实时/语音模型 {len(ids)} 个（推荐模型已置顶）。", merged

        if provider_id == ProviderID.QWEN.value:
            key = config.qwen_api_key.strip()
            if not key:
                return False, "请先填写阿里云百炼 DashScope API Key 后再读取列表（已加载内置推荐模型）。", presets
            region = config.qwen_region.strip() or "cn-beijing"
            base = (
                "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/models"
                if region == "ap-southeast-1"
                else "https://dashscope.aliyuncs.com/compatible-mode/v1/models"
            )
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(base, headers={"Authorization": f"Bearer {key}"})
            if not (200 <= resp.status_code < 300):
                return False, f"百炼模型列表读取失败（HTTP {resp.status_code}），已保留内置推荐列表。", presets
            data = resp.json().get("data") or []
            ids = [
                str(m["id"])
                for m in data
                if isinstance(m, dict)
                and m.get("id")
                and any(k in str(m["id"]).lower() for k in ("livetranslate", "realtime", "omni", "qwen3"))
            ]
            merged = merge_fetched_models(provider_id, ids)
            return True, f"已从阿里云百炼读取 {len(ids)} 个相关模型（推荐同传模型已置顶）。", merged

        if provider_id == ProviderID.OPENAI.value:
            key = config.openai_api_key.strip()
            if not key:
                return False, "请先填写 OpenAI API Key 后再读取模型列表（已加载内置推荐模型）。", presets
            url = derive_models_http_url(config.openai_ws_url, "https://api.openai.com/v1/models")
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, headers={"Authorization": f"Bearer {key}"})
            if not (200 <= resp.status_code < 300):
                return False, f"OpenAI 模型列表读取失败（HTTP {resp.status_code}），已保留内置推荐列表。", presets
            data = resp.json().get("data") or []
            all_ids = [str(m["id"]) for m in data if isinstance(m, dict) and m.get("id")]
            rt_ids = [mid for mid in all_ids if any(k in mid.lower() for k in ("realtime", "translate", "audio"))]
            ids = rt_ids or all_ids[:40]
            merged = merge_fetched_models(provider_id, ids)
            return True, f"已读取 OpenAI 可用实时模型 {len(ids)} 个（推荐模型已置顶）。", merged

        if provider_id == ProviderID.DOUBAO.value:
            return (
                True,
                "火山引擎豆包同传 2.0 使用控制台 Resource ID（默认推荐 volc.service_type.10053），已加载官方推荐列表。",
                presets,
            )

        if provider_id == ProviderID.CUSTOM_REALTIME.value:
            key = config.custom_api_key.strip()
            ws_url = config.custom_ws_url.strip()
            if not ws_url or not key:
                return False, "请先填写自定义 WSS 地址与 API Key（已加载推荐模板）。", presets
            url = derive_models_http_url(ws_url)
            headers = {"Authorization": f"Bearer {key}"}
            if config.custom_extra_headers_json.strip():
                try:
                    extra = json.loads(config.custom_extra_headers_json)
                    if isinstance(extra, dict):
                        headers.update({str(k): str(v) for k, v in extra.items()})
                except Exception:
                    pass
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, headers=headers)
            if not (200 <= resp.status_code < 300):
                return False, f"自定义网关 {url} 返回 HTTP {resp.status_code}，可直接在下拉框手动输入模型名。", presets
            data = resp.json().get("data") or []
            ids = [str(m["id"]) for m in data if isinstance(m, dict) and m.get("id")][:60]
            merged = merge_fetched_models(provider_id, ids)
            return True, f"已从自定义网关读取 {len(ids)} 个模型。", merged

    except Exception as exc:
        LiveSubLogger.log("ModelCatalog", f"fetch failed for {provider_id}: {exc}")
        return False, f"读取模型列表失败：{exc}（已保留内置推荐列表）", presets

    return True, "已加载内置推荐模型。", presets
