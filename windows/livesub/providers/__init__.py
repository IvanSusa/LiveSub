"""Pluggable real-time translation provider registry, model catalog, and multi-provider voice clone services."""

from livesub.providers.base import (
    ProviderEvent,
    ProviderEventType,
    ProviderMetadata,
    ProviderRegistry,
    RealtimeTranslateProvider,
    SessionOptions,
)
from livesub.providers.doubao_provider import DoubaoASTProvider
from livesub.providers.gemini_provider import GeminiLiveProvider, GeminiVoiceService
from livesub.providers.model_catalog import (
    ModelOption,
    build_preset_options,
    derive_models_http_url,
    fetch_available_models,
    merge_fetched_models,
)
from livesub.providers.openai_provider import CustomRealtimeProvider, OpenAIRealtimeProvider
from livesub.providers.qwen_provider import QwenLiveTranslateProvider
from livesub.providers.voice_clone_services import (
    ClonedVoiceInfo,
    ElevenLabsVoiceCloneService,
    QwenVoiceCloneService,
)

# Register all built-in providers cleanly
ProviderRegistry.register(GeminiLiveProvider)
ProviderRegistry.register(QwenLiveTranslateProvider)
ProviderRegistry.register(OpenAIRealtimeProvider)
ProviderRegistry.register(DoubaoASTProvider)
ProviderRegistry.register(CustomRealtimeProvider)

__all__ = [
    "ProviderEvent",
    "ProviderEventType",
    "ProviderMetadata",
    "ProviderRegistry",
    "RealtimeTranslateProvider",
    "SessionOptions",
    "GeminiLiveProvider",
    "GeminiVoiceService",
    "QwenLiveTranslateProvider",
    "OpenAIRealtimeProvider",
    "DoubaoASTProvider",
    "CustomRealtimeProvider",
    "ModelOption",
    "build_preset_options",
    "derive_models_http_url",
    "fetch_available_models",
    "merge_fetched_models",
    "ClonedVoiceInfo",
    "QwenVoiceCloneService",
    "ElevenLabsVoiceCloneService",
]
