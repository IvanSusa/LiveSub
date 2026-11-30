"""Pluggable real-time translation provider registry and built-in adapters."""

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
from livesub.providers.openai_provider import CustomRealtimeProvider, OpenAIRealtimeProvider
from livesub.providers.qwen_provider import QwenLiveTranslateProvider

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
]
