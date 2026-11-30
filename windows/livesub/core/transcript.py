"""Streaming bilingual transcript accumulator and Markdown / PlainText / SRT exporters."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict, List, Optional

from livesub.core.models import SpeakerTrack, SubtitleSegment


class TranscriptAccumulator:
    """Merges incremental input/output streaming fragments into clean bilingual segments."""

    def __init__(self, max_monologue_length: int = 160, pause_split_seconds: float = 3.5) -> None:
        self.max_monologue_length = max_monologue_length
        self.pause_split_seconds = pause_split_seconds
        self._finalized: List[SubtitleSegment] = []
        self._active: Dict[SpeakerTrack, SubtitleSegment] = {}
        self._last_update: Dict[SpeakerTrack, datetime] = {}

    @property
    def all_visible_segments(self) -> List[SubtitleSegment]:
        out = list(self._finalized)
        for track in (SpeakerTrack.REMOTE, SpeakerTrack.LOCAL):
            seg = self._active.get(track)
            if seg and (seg.original_text or seg.translated_text):
                out.append(seg)
        out.sort(key=lambda s: s.timestamp)
        return out

    @staticmethod
    def merge_fragment(existing: str, incoming: str) -> str:
        inc = incoming
        if not inc.strip():
            return existing
        if not existing:
            return inc.strip()

        # If provider sends full cumulative text instead of delta
        if inc.strip().startswith(existing) and len(inc.strip()) > len(existing):
            return inc.strip()

        inc_stripped = inc.lstrip()
        if not inc_stripped:
            return existing

        last_ch = existing[-1]
        first_ch = inc_stripped[0]
        is_cjk_last = _is_cjk(last_ch)
        is_cjk_first = _is_cjk(first_ch)
        is_punct_first = first_ch in ",.!?;:，。！？；：、)]}”’"

        if is_punct_first or is_cjk_last or is_cjk_first or existing.endswith((" ", "\n", "-", "(")):
            return (existing + inc_stripped).strip()
        return (existing + " " + inc_stripped).strip()

    def append_input(
        self,
        speaker: SpeakerTrack,
        text: str,
        language_code: Optional[str],
        target_language_code: str,
        speaker_label: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> None:
        if not text.strip():
            return
        ts = now or datetime.now()
        self._maybe_split(speaker, ts)
        seg = self._get_or_create(speaker, target_language_code, speaker_label, ts)
        seg.original_text = self.merge_fragment(seg.original_text, text)
        if language_code:
            seg.source_language_code = language_code
        self._last_update[speaker] = ts

    def append_output(
        self,
        speaker: SpeakerTrack,
        text: str,
        target_language_code: str,
        speaker_label: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> None:
        if not text.strip():
            return
        ts = now or datetime.now()
        self._maybe_split(speaker, ts)
        seg = self._get_or_create(speaker, target_language_code, speaker_label, ts)
        seg.translated_text = self.merge_fragment(seg.translated_text, text)
        self._last_update[speaker] = ts

    def finalize_turn(self, speaker: SpeakerTrack) -> None:
        seg = self._active.pop(speaker, None)
        if seg and (seg.original_text or seg.translated_text):
            seg.is_final = True
            self._finalized.append(seg)

    def finalize_all(self) -> None:
        for track in list(self._active.keys()):
            self.finalize_turn(track)

    def clear(self) -> None:
        self._finalized.clear()
        self._active.clear()
        self._last_update.clear()

    def _maybe_split(self, speaker: SpeakerTrack, now: datetime) -> None:
        seg = self._active.get(speaker)
        if seg is None:
            return
        last_ts = self._last_update.get(speaker)
        long_pause = last_ts is not None and (now - last_ts).total_seconds() >= self.pause_split_seconds
        too_long = (
            len(seg.translated_text) >= self.max_monologue_length
            or len(seg.original_text) >= self.max_monologue_length
        ) and (
            seg.translated_text.endswith((".", "!", "?", "。", "！", "？"))
            or seg.original_text.endswith((".", "!", "?", "。", "！", "？"))
        )
        if long_pause or too_long:
            self.finalize_turn(speaker)

    def _get_or_create(
        self,
        speaker: SpeakerTrack,
        target_language_code: str,
        speaker_label: Optional[str],
        now: datetime,
    ) -> SubtitleSegment:
        seg = self._active.get(speaker)
        if seg is None:
            seg = SubtitleSegment(
                speaker=speaker,
                speaker_id=speaker.value,
                speaker_label=speaker_label or speaker.display_name,
                timestamp=now,
                target_language_code=target_language_code,
            )
            self._active[speaker] = seg
        return seg


class TranscriptExporter:
    @staticmethod
    def to_markdown(segments: List[SubtitleSegment]) -> str:
        lines = [
            "# LiveSub 会议双语记录",
            f"_导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}_",
            "",
        ]
        for seg in segments:
            t = seg.timestamp.strftime("%H:%M:%S")
            lines.append(f"### [{t}] **{seg.speaker_label}**")
            if seg.translated_text:
                lines.append(f"- 译文：{seg.translated_text}")
            if seg.original_text:
                lines.append(f"- 原文：{seg.original_text}")
            lines.append("")
        return "\n".join(lines).strip() + "\n"

    @staticmethod
    def to_plain_text(segments: List[SubtitleSegment]) -> str:
        lines: List[str] = []
        for seg in segments:
            t = seg.timestamp.strftime("%H:%M:%S")
            lines.append(f"[{t}] {seg.speaker_label}: {seg.translated_text or seg.original_text}")
            if seg.original_text and seg.translated_text:
                lines.append(f"    (原文) {seg.original_text}")
        return "\n".join(lines).strip() + "\n"

    @staticmethod
    def to_srt(segments: List[SubtitleSegment]) -> str:
        if not segments:
            return ""
        base_ts = segments[0].timestamp
        blocks: List[str] = []
        for idx, seg in enumerate(segments, start=1):
            start_sec = max(0.0, (seg.timestamp - base_ts).total_seconds())
            if idx < len(segments):
                next_sec = max(start_sec + 1.0, (segments[idx].timestamp - base_ts).total_seconds())
                end_sec = min(start_sec + 6.0, next_sec)
            else:
                end_sec = start_sec + 4.0
            body_lines = []
            if seg.translated_text:
                body_lines.append(f"[{seg.speaker_label}] {seg.translated_text}")
            if seg.original_text:
                body_lines.append(seg.original_text)
            blocks.append(
                f"{idx}\n{_fmt_srt_time(start_sec)} --> {_fmt_srt_time(end_sec)}\n" + "\n".join(body_lines)
            )
        return "\n\n".join(blocks) + "\n"


def _fmt_srt_time(seconds: float) -> str:
    td = timedelta(seconds=seconds)
    total_ms = int(round(td.total_seconds() * 1000))
    hrs, rem = divmod(total_ms, 3_600_000)
    mins, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1_000)
    return f"{hrs:02d}:{mins:02d}:{secs:02d},{ms:03d}"


def _is_cjk(ch: str) -> bool:
    cp = ord(ch)
    return 0x4E00 <= cp <= 0x9FFF or 0x3040 <= cp <= 0x30FF or 0xAC00 <= cp <= 0xD7AF
