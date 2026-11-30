"""Base interface and registry for pluggable real-time speech translation providers.

Adding a new simultaneous translation model only requires subclassing
`RealtimeTranslateProvider` and registering it with `ProviderRegistry.register(...)`.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Dict, List, Optional, Tuple, Type

from livesub.core.models import (
    LiveSubConfig,
    ProviderID,
    SpeakerTrack,
    TrackConnectionState,
)


class ProviderEventType(str, Enum):
    STATE_CHANGED = "state_changed"
    INPUT_TRANSCRIPT = "input_transcript"
    OUTPUT_TRANSCRIPT = "output_transcript"
    AUDIO_PCM24K = "audio_pcm24k"
    TURN_COMPLETE = "turn_complete"
    INTERRUPTED = "interrupted"


@dataclass
class ProviderEvent:
    kind: ProviderEventType
    state: Optional[TrackConnectionState] = None
    text: str = ""
    language_code: Optional[str] = None
    audio_pcm24k: bytes = b""
    error_message: str = ""


EventCallback = Callable[[ProviderEvent], None]


@dataclass
class SessionOptions:
    track: SpeakerTrack
    target_language_code: str
    echo_target_language: bool
    system_instruction: str
    glossary_prompt: str
    want_audio_output: bool
    config: LiveSubConfig


@dataclass(frozen=True)
class ProviderMetadata:
    provider_id: ProviderID
    display_name: str
    short_label: str
    supports_native_voice_clone: bool
    china_direct_friendly: bool
    description: str


class RealtimeTranslateProvider(abc.ABC):
    """Abstract base class for every streaming speech-to-speech / speech-to-text translator."""

    metadata: ProviderMetadata

    def __init__(self, track: SpeakerTrack, on_event: EventCallback) -> None:
        self.track = track
        self.on_event = on_event

    @abc.abstractmethod
    async def connect(self, options: SessionOptions) -> None:
        """Starts the streaming session and runs until `disconnect()` is called."""

    @abc.abstractmethod
    async def send_audio_chunk(self, pcm16k_mono: bytes) -> None:
        """Streams a 100ms (3,200 byte) 16 kHz Int16 mono PCM chunk to the provider."""

    @abc.abstractmethod
    async def disconnect(self) -> None:
        """Gracefully terminates the session and background reconnect loops."""

    @classmethod
    @abc.abstractmethod
    async def test_connection(cls, config: LiveSubConfig) -> Tuple[bool, str]:
        """Performs a fast handshake test and returns `(success, human_readable_message)`."""


class ProviderRegistry:
    _providers: Dict[str, Type[RealtimeTranslateProvider]] = {}

    @classmethod
    def register(cls, provider_cls: Type[RealtimeTranslateProvider]) -> None:
        cls._providers[provider_cls.metadata.provider_id.value] = provider_cls

    @classmethod
    def get(cls, provider_id: str) -> Type[RealtimeTranslateProvider]:
        if provider_id in cls._providers:
            return cls._providers[provider_id]
        # Default fallback to first registered provider
        return next(iter(cls._providers.values()))

    @classmethod
    def all_metadata(cls) -> List[ProviderMetadata]:
        return [p.metadata for p in cls._providers.values()]

    @classmethod
    def create(
        cls,
        provider_id: str,
        track: SpeakerTrack,
        on_event: EventCallback,
    ) -> RealtimeTranslateProvider:
        provider_cls = cls.get(provider_id)
        return provider_cls(track=track, on_event=on_event)
