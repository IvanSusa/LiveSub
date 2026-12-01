"""Acoustic echo/barge-in gating, repetition loop detection, TTS clause sanitization, and hallucination guards."""

from __future__ import annotations

import re
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, List, Optional, Tuple

from livesub.core.models import DuplexMode


@dataclass
class BargeInResult:
    to_send: List[bytes] = field(default_factory=list)
    hold_playback_seconds: Optional[float] = None
    did_barge_in: bool = False
    suppressed_echo: bool = False


class EchoBargeInGate:
    """Prevents acoustic echo loops on speakers while supporting effortless barge-in,
    and unlocks full continuous simultaneous interpretation when wearing headphones.
    """

    def __init__(
        self,
        echo_tail_seconds: float = 0.65,
        user_hold_seconds: float = 0.75,
        user_speech_db: float = -45.0,
    ) -> None:
        self._lock = threading.Lock()
        self.echo_tail_seconds = echo_tail_seconds
        self.user_hold_seconds = user_hold_seconds
        self.user_speech_db = user_speech_db
        self._mode = DuplexMode.SMART_TURN_TAKING
        self._echo_envelope_db = -40.0
        self._barge_streak = 0
        self._barge_buffer: Deque[bytes] = deque(maxlen=3)
        self._in_user_turn_until = 0.0

    def set_mode(self, mode: DuplexMode) -> None:
        with self._lock:
            self._mode = mode

    def reset(self) -> None:
        with self._lock:
            self._echo_envelope_db = -40.0
            self._barge_streak = 0
            self._barge_buffer.clear()
            self._in_user_turn_until = 0.0

    def is_suppressing_echo(self, seconds_since_audible: float, now: Optional[float] = None) -> bool:
        ts = now if now is not None else time.monotonic()
        with self._lock:
            if self._mode == DuplexMode.CONTINUOUS_HEADPHONES:
                return False
            if ts < self._in_user_turn_until:
                return False
            return seconds_since_audible < self.echo_tail_seconds

    def process(
        self,
        chunk: bytes,
        chunk_db: float,
        seconds_since_audible: float,
        now: Optional[float] = None,
    ) -> BargeInResult:
        ts = now if now is not None else time.monotonic()
        with self._lock:
            if self._mode == DuplexMode.CONTINUOUS_HEADPHONES:
                return BargeInResult(to_send=[chunk])

            tts_audible = seconds_since_audible < self.echo_tail_seconds

            if not tts_audible:
                self._barge_streak = 0
                self._barge_buffer.clear()
                hold: Optional[float] = None
                if chunk_db >= self.user_speech_db:
                    self._in_user_turn_until = ts + self.user_hold_seconds
                    hold = self.user_hold_seconds
                return BargeInResult(to_send=[chunk], hold_playback_seconds=hold)

            # TTS is audible
            if self._mode == DuplexMode.HALF_DUPLEX_MUTE:
                return BargeInResult(
                    to_send=[bytes(len(chunk))],
                    suppressed_echo=True,
                )

            # Smart turn-taking: user actively barged in
            if ts < self._in_user_turn_until:
                if chunk_db >= self.user_speech_db:
                    self._in_user_turn_until = ts + self.user_hold_seconds
                    return BargeInResult(to_send=[chunk], hold_playback_seconds=self.user_hold_seconds)
                return BargeInResult(to_send=[chunk])

            # Track adaptive speaker-echo floor
            if chunk_db < self._echo_envelope_db + 8.0:
                self._echo_envelope_db = 0.85 * self._echo_envelope_db + 0.15 * chunk_db
                self._barge_streak = 0
                self._barge_buffer.append(chunk)
                return BargeInResult(to_send=[bytes(len(chunk))], suppressed_echo=True)

            # Strong voice well above echo envelope -> check 2-chunk barge-in confirmation
            self._barge_buffer.append(chunk)
            self._barge_streak += 1
            if self._barge_streak >= 2 and chunk_db >= max(self.user_speech_db + 4.0, self._echo_envelope_db + 9.0):
                flushed = list(self._barge_buffer)
                self._barge_buffer.clear()
                self._barge_streak = 0
                self._in_user_turn_until = ts + self.user_hold_seconds
                return BargeInResult(
                    to_send=flushed,
                    hold_playback_seconds=self.user_hold_seconds,
                    did_barge_in=True,
                )

            return BargeInResult(to_send=[bytes(len(chunk))], suppressed_echo=True)


class EchoLoopGuard:
    """Detects self-echo leaks and autoregressive repetition loops ('Yes. Yes. Yes.')."""

    def __init__(self, window_seconds: float = 10.0) -> None:
        self._lock = threading.Lock()
        self.window_seconds = window_seconds
        self._spoken_tts: Deque[Tuple[float, str]] = deque(maxlen=40)
        self._recent_tokens: Deque[Tuple[float, str]] = deque(maxlen=12)
        self._recent_user_utterances: Deque[Tuple[float, str]] = deque(maxlen=20)

    @staticmethod
    def contains_cjk(text: str) -> bool:
        return any(0x4E00 <= ord(ch) <= 0x9FFF for ch in text)

    def reset(self) -> None:
        with self._lock:
            self._spoken_tts.clear()
            self._recent_tokens.clear()
            self._recent_user_utterances.clear()

    def record_user_utterance(self, text: str, now: Optional[float] = None) -> None:
        ts = now if now is not None else time.monotonic()
        compact = _compact_chars(text)
        if len(compact) < 4:
            return
        with self._lock:
            self._recent_user_utterances.append((ts, compact))

    def detect_repeated_utterance_echo(
        self,
        input_text: str,
        seconds_since_tts_audible: float,
        now: Optional[float] = None,
    ) -> bool:
        """B7 fix: catches cross-lingual echo where speaker English TTS is re-transcribed by ASR back
        into almost the exact same Chinese sentence the user spoke 2-15 seconds earlier.
        """
        if seconds_since_tts_audible >= 1.2:
            return False
        compact = _compact_chars(input_text)
        if len(compact) < 4:
            return False
        in_bigrams = _char_bigrams(compact)
        if not in_bigrams:
            return False
        ts = now if now is not None else time.monotonic()
        with self._lock:
            candidates = [
                prev
                for prev_ts, prev in self._recent_user_utterances
                if 1.8 <= (ts - prev_ts) <= 15.0
            ]
        for prev in candidates:
            prev_bigrams = _char_bigrams(prev)
            if not prev_bigrams:
                continue
            overlap = len(in_bigrams & prev_bigrams) / float(min(len(in_bigrams), len(prev_bigrams)))
            if overlap >= 0.80:
                return True
        return False

    def record_spoken_tts(self, text: str, now: Optional[float] = None) -> None:
        ts = now if now is not None else time.monotonic()
        norm = _normalize_words(text)
        if not norm:
            return
        with self._lock:
            self._spoken_tts.append((ts, norm))

    def record_and_detect_repetition_loop(self, text: str, now: Optional[float] = None) -> bool:
        ts = now if now is not None else time.monotonic()
        token = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", text.lower())
        if not token or len(token) > 12:
            return False
        with self._lock:
            self._recent_tokens.append((ts, token))
            recent = [t for t_ts, t in self._recent_tokens if ts - t_ts <= 3.5]
            return len(recent) >= 3 and recent[-1] == recent[-2] == recent[-3]

    def is_likely_self_echo(
        self,
        input_text: str,
        detected_language: Optional[str],
        target_language: str,
        echo_target_language: bool,
        is_tts_recently_active: bool,
        now: Optional[float] = None,
    ) -> bool:
        if not is_tts_recently_active:
            return False
        if self.contains_cjk(input_text) and target_language.startswith("en"):
            return False

        ts = now if now is not None else time.monotonic()
        norm_in = _normalize_words(input_text)
        if not norm_in:
            return False

        # Short non-CJK misheard room noise like "Da." while TTS is playing
        if len(norm_in) <= 3 and not self.contains_cjk(input_text):
            return True

        with self._lock:
            active_tts = " ".join(
                txt for t_ts, txt in self._spoken_tts if ts - t_ts <= self.window_seconds
            )
        if not active_tts:
            return False

        in_words = set(norm_in.split())
        tts_words = set(active_tts.split())
        if in_words and len(in_words & tts_words) / len(in_words) >= 0.60:
            return True

        if (
            not echo_target_language
            and detected_language
            and detected_language.lower().startswith(target_language.lower()[:2])
            and len(in_words) >= 2
        ):
            return True
        return False


_FILLER_RE = re.compile(r"(?i)(?:^|[\s,])(?:uh|um|erm|er|ah)(?:[,\s]+|$)")


def sanitize_clause_for_tts(raw: str) -> Optional[str]:
    """Cleans translated clauses for neural TTS (removes hesitation fillers, closes trailing commas)."""
    text = raw.strip()
    if not text:
        return None
    # Run twice to catch consecutive fillers like "uh, um,"
    for _ in range(2):
        text = _FILLER_RE.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = text.lstrip(",;:.，；：。-— ")
    if not text:
        return None
    alnum = sum(1 for ch in text if ch.isalnum())
    if alnum < 2:
        return None
    text = text.rstrip(",;:-—，；：、… ")
    if not text:
        return None
    if text[-1] not in ".!?。！？":
        text += "."
    return text


def max_expected_tts_duration_seconds(text: str) -> float:
    """Upper bound on legitimate TTS duration to detect generative TTS hallucinations."""
    trimmed = text.strip()
    if not trimmed:
        return 2.0
    words = len(trimmed.split())
    cjk = sum(
        1
        for ch in trimmed
        if 0x4E00 <= ord(ch) <= 0x9FFF or 0x3040 <= ord(ch) <= 0x30FF or 0xAC00 <= ord(ch) <= 0xD7AF
    )
    latin_units = max(float(words), max(0, len(trimmed) - cjk) / 5.5)
    est = latin_units * 0.65 + cjk * 0.35 + 2.6
    return max(4.0, min(20.0, est))


def _normalize_words(text: str) -> str:
    cleaned = re.sub(r"[^a-z0-9\u4e00-\u9fff\s]+", " ", text.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _compact_chars(text: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", text.lower())


def _char_bigrams(compact: str) -> set[str]:
    if len(compact) < 2:
        return {compact} if compact else set()
    return {compact[i : i + 2] for i in range(len(compact) - 1)}
