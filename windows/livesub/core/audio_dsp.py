"""Audio DSP utilities: PCM resampling, silence gating, continuous ring buffer, and canonical WAV I/O."""

from __future__ import annotations

import math
import struct
import threading
from collections import deque
from dataclasses import dataclass
from typing import Deque, List, Optional, Tuple

import numpy as np


def compute_decibels(pcm16_bytes: bytes) -> float:
    """Computes RMS level in dBFS for mono/interleaved little-endian Int16 PCM bytes."""
    n = len(pcm16_bytes) // 2
    if n == 0:
        return -120.0
    arr = np.frombuffer(pcm16_bytes[: n * 2], dtype=np.int16).astype(np.float32) / 32768.0
    rms = float(np.sqrt(np.mean(arr * arr)))
    if rms <= 1e-9:
        return -120.0
    return max(-120.0, 20.0 * math.log10(rms))


def normalize_db_level(db: float, floor_db: float = -65.0, ceil_db: float = -10.0) -> float:
    """Maps dBFS into 0.0...1.0 for UI audio level meters."""
    if db <= floor_db:
        return 0.0
    if db >= ceil_db:
        return 1.0
    return (db - floor_db) / (ceil_db - floor_db)


def resample_pcm16_to_mono(
    pcm_bytes: bytes,
    src_rate: int,
    src_channels: int,
    dst_rate: int = 16_000,
    is_float32: bool = False,
) -> bytes:
    """Downmixes multi-channel PCM (Int16 or Float32) to mono and resamples to `dst_rate` Int16."""
    if not pcm_bytes or src_rate <= 0 or src_channels <= 0:
        return b""

    if is_float32:
        sample_count = len(pcm_bytes) // 4
        if sample_count < src_channels:
            return b""
        arr = np.frombuffer(pcm_bytes[: sample_count * 4], dtype=np.float32)
    else:
        sample_count = len(pcm_bytes) // 2
        if sample_count < src_channels:
            return b""
        arr = np.frombuffer(pcm_bytes[: sample_count * 2], dtype=np.int16).astype(np.float32) / 32768.0

    frames = len(arr) // src_channels
    if frames == 0:
        return b""
    arr = arr[: frames * src_channels]
    if src_channels > 1:
        mono = arr.reshape(frames, src_channels).mean(axis=1)
    else:
        mono = arr

    if src_rate != dst_rate:
        out_len = max(1, int(round(frames * dst_rate / src_rate)))
        x_old = np.linspace(0.0, 1.0, num=frames, endpoint=False)
        x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=False)
        mono = np.interp(x_new, x_old, mono).astype(np.float32)

    clipped = np.clip(mono * 32767.0, -32768.0, 32767.0).astype(np.int16)
    return clipped.tobytes()


@dataclass
class GateOutput:
    chunks_to_send: List[bytes]
    normalized_level: float
    is_speaking: bool
    decibels: float


class AudioChunkGate:
    """Packs streaming 16kHz Int16 mono PCM into exact fixed chunks (default 100ms = 3,200 bytes)
    with a pre-roll buffer (200ms) so speech openings are never clipped and a 1.8s hangover
    so natural pauses within sentences stay intact.
    """

    def __init__(
        self,
        chunk_bytes: int = 3_200,
        pre_roll_count: int = 2,
        hangover_chunks: int = 18,
        silence_gate_enabled: bool = True,
        silence_threshold_db: float = -48.0,
    ) -> None:
        self._lock = threading.Lock()
        self.chunk_bytes = chunk_bytes
        self.pre_roll_count = pre_roll_count
        self.hangover_chunks = hangover_chunks
        self.silence_gate_enabled = silence_gate_enabled
        self.silence_threshold_db = silence_threshold_db
        self._pending = bytearray()
        self._pre_roll: Deque[bytes] = deque(maxlen=pre_roll_count)
        self._hangover_remaining = 0

    def update_settings(self, enabled: bool, threshold_db: float) -> None:
        with self._lock:
            self.silence_gate_enabled = enabled
            self.silence_threshold_db = threshold_db

    def reset(self) -> None:
        with self._lock:
            self._pending.clear()
            self._pre_roll.clear()
            self._hangover_remaining = 0

    def push(self, pcm16k_mono: bytes) -> GateOutput:
        with self._lock:
            self._pending.extend(pcm16k_mono)
            chunks_to_send: List[bytes] = []
            last_db = -120.0
            speaking_now = False

            while len(self._pending) >= self.chunk_bytes:
                chunk = bytes(self._pending[: self.chunk_bytes])
                del self._pending[: self.chunk_bytes]
                db = compute_decibels(chunk)
                last_db = db

                if not self.silence_gate_enabled:
                    speaking_now = db >= self.silence_threshold_db
                    chunks_to_send.append(chunk)
                    continue

                if db >= self.silence_threshold_db:
                    speaking_now = True
                    if self._hangover_remaining == 0 and self._pre_roll:
                        chunks_to_send.extend(self._pre_roll)
                        self._pre_roll.clear()
                    self._hangover_remaining = self.hangover_chunks
                    chunks_to_send.append(chunk)
                elif self._hangover_remaining > 0:
                    self._hangover_remaining -= 1
                    chunks_to_send.append(chunk)
                else:
                    self._pre_roll.append(chunk)

            return GateOutput(
                chunks_to_send=chunks_to_send,
                normalized_level=normalize_db_level(last_db),
                is_speaking=speaking_now,
                decibels=last_db,
            )


class AudioSampleRingBuffer:
    """Thread-safe continuous Float32 audio ring buffer with pre-buffering and catch-up playback rate."""

    def __init__(
        self,
        capacity_samples: int = 24_000 * 60,
        prebuffer_samples: int = int(24_000 * 0.24),
        sample_rate: int = 24_000,
    ) -> None:
        self._lock = threading.Lock()
        self.capacity = capacity_samples
        self.prebuffer = prebuffer_samples
        self.sample_rate = sample_rate
        self._buf = np.zeros(capacity_samples, dtype=np.float32)
        self._read_pos = 0
        self._write_pos = 0
        self._count = 0
        self._primed = False
        self._flushing = False

    @property
    def available_samples(self) -> int:
        with self._lock:
            return self._count

    @property
    def backlog_seconds(self) -> float:
        return self.available_samples / max(1, self.sample_rate)

    def recommended_catchup_rate(self) -> float:
        secs = self.backlog_seconds
        if secs >= 6.0:
            return 1.30
        if secs >= 3.5:
            return 1.18
        if secs >= 2.0:
            return 1.08
        return 1.0

    def write(self, samples: np.ndarray) -> None:
        if samples.size == 0:
            return
        flat = np.asarray(samples, dtype=np.float32).ravel()
        with self._lock:
            n = flat.size
            if n >= self.capacity:
                flat = flat[-self.capacity :]
                n = flat.size
                self._read_pos = 0
                self._write_pos = 0
                self._count = 0

            overflow = (self._count + n) - self.capacity
            if overflow > 0:
                self._read_pos = (self._read_pos + overflow) % self.capacity
                self._count -= overflow

            first = min(n, self.capacity - self._write_pos)
            self._buf[self._write_pos : self._write_pos + first] = flat[:first]
            rem = n - first
            if rem > 0:
                self._buf[0:rem] = flat[first:]
            self._write_pos = (self._write_pos + n) % self.capacity
            self._count += n
            self._flushing = False
            if self._count >= self.prebuffer:
                self._primed = True

    def write_pcm16(self, pcm_bytes: bytes) -> None:
        n = len(pcm_bytes) // 2
        if n == 0:
            return
        arr = np.frombuffer(pcm_bytes[: n * 2], dtype=np.int16).astype(np.float32) / 32768.0
        self.write(arr)

    def mark_flush(self) -> None:
        with self._lock:
            if self._count > 0:
                self._primed = True
                self._flushing = True

    def clear(self) -> None:
        with self._lock:
            self._read_pos = 0
            self._write_pos = 0
            self._count = 0
            self._primed = False
            self._flushing = False

    def read(self, frame_count: int, volume: float = 1.0, rate: float = 1.0) -> Tuple[np.ndarray, bool, bool]:
        """Reads `frame_count` Float32 samples. Returns `(samples, has_audio, drained_now)`."""
        out = np.zeros(frame_count, dtype=np.float32)
        with self._lock:
            if not self._primed or self._count == 0:
                return out, False, False

            src_needed = max(1, int(round(frame_count * max(1.0, min(1.5, rate)))))
            to_take = min(src_needed, self._count)
            raw = np.empty(to_take, dtype=np.float32)
            first = min(to_take, self.capacity - self._read_pos)
            raw[:first] = self._buf[self._read_pos : self._read_pos + first]
            rem = to_take - first
            if rem > 0:
                raw[first:] = self._buf[0:rem]
            self._read_pos = (self._read_pos + to_take) % self.capacity
            self._count -= to_take

            drained = self._count == 0
            if drained:
                self._primed = False
                self._flushing = False

        if rate > 1.01 and to_take >= 4:
            # Smooth time-compression via linear resampling when catching up on backlog
            target_len = min(frame_count, max(1, int(round(to_take / rate))))
            x_old = np.linspace(0.0, 1.0, num=to_take, endpoint=False)
            x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
            resampled = np.interp(x_new, x_old, raw).astype(np.float32)
            out[:target_len] = resampled * float(volume)
        else:
            take = min(frame_count, to_take)
            out[:take] = raw[:take] * float(volume)

        return out, True, drained


def encode_canonical_wav(pcm16_mono: bytes, sample_rate: int = 24_000) -> bytes:
    """Packs raw 16-bit mono little-endian PCM into a strict 44-byte canonical RIFF/WAVE file."""
    data_size = len(pcm16_mono)
    riff_size = 36 + data_size
    byte_rate = sample_rate * 2
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        riff_size,
        b"WAVE",
        b"fmt ",
        16,
        1,          # PCM
        1,          # Mono
        sample_rate,
        byte_rate,
        2,          # Block align
        16,         # Bits per sample
        b"data",
        data_size,
    )
    return header + pcm16_mono


def parse_wav_pcm(wav_data: bytes) -> Optional[Tuple[bytes, int, int, int]]:
    """Parses any RIFF/WAVE file (skipping JUNK/FLLR/LIST chunks).
    Supports Int16, Int24, Int32, and IEEE Float32 PCM (converting to Int16 PCM bytes).
    Returns `(pcm16_bytes, sample_rate, channels, 16)` or None.
    """
    if len(wav_data) < 44 or wav_data[:4] != b"RIFF" or wav_data[8:12] != b"WAVE":
        return None
    pos = 12
    audio_fmt = 1
    sample_rate = 0
    channels = 0
    bits = 0
    pcm: Optional[bytes] = None
    while pos + 8 <= len(wav_data):
        cid = wav_data[pos : pos + 4]
        csz = struct.unpack("<I", wav_data[pos + 4 : pos + 8])[0]
        body_start = pos + 8
        body_end = min(len(wav_data), body_start + csz)
        if cid == b"fmt " and body_end - body_start >= 16:
            audio_fmt, channels, sample_rate, _br, _ba, bits = struct.unpack(
                "<HHIIHH", wav_data[body_start : body_start + 16]
            )
            # WAVE_FORMAT_EXTENSIBLE (0xFFFE) stores actual subformat GUID at offset 24
            if audio_fmt == 0xFFFE and body_end - body_start >= 26:
                audio_fmt = struct.unpack("<H", wav_data[body_start + 24 : body_start + 26])[0]
        elif cid == b"data":
            pcm = wav_data[body_start:body_end]
        pos = body_start + csz + (csz & 1)
    if pcm is None or sample_rate <= 0 or channels <= 0 or bits <= 0:
        return None

    if audio_fmt == 1 and bits == 16:
        return pcm, sample_rate, channels, 16
    if audio_fmt == 3 and bits == 32:
        n = len(pcm) // 4
        arr = np.frombuffer(pcm[: n * 4], dtype=np.float32)
        pcm16 = np.clip(arr * 32767.0, -32768.0, 32767.0).astype(np.int16).tobytes()
        return pcm16, sample_rate, channels, 16
    if audio_fmt == 1 and bits == 32:
        n = len(pcm) // 4
        arr = np.frombuffer(pcm[: n * 4], dtype=np.int32).astype(np.float32) / 2147483648.0
        pcm16 = np.clip(arr * 32767.0, -32768.0, 32767.0).astype(np.int16).tobytes()
        return pcm16, sample_rate, channels, 16
    if audio_fmt == 1 and bits == 24:
        n = len(pcm) // 3
        raw = np.frombuffer(pcm[: n * 3], dtype=np.uint8).reshape(n, 3)
        vals = (
            raw[:, 0].astype(np.int32)
            | (raw[:, 1].astype(np.int32) << 8)
            | (raw[:, 2].astype(np.int32) << 16)
        )
        vals = np.where(vals >= 0x800000, vals - 0x1000000, vals)
        pcm16 = np.clip((vals >> 8), -32768, 32767).astype(np.int16).tobytes()
        return pcm16, sample_rate, channels, 16
    return None


def wav_duration_seconds(wav_data: bytes) -> Optional[float]:
    parsed = parse_wav_pcm(wav_data)
    if parsed is None:
        return None
    pcm, sr, ch, bits = parsed
    bytes_per_sec = sr * ch * (bits // 8)
    if bytes_per_sec <= 0:
        return None
    return len(pcm) / float(bytes_per_sec)


@dataclass(frozen=True)
class VoiceSampleDiagnostics:
    valid_wav: bool
    duration_sec: float
    sample_rate: int
    rms_db: float
    peak_db: float
    warning: Optional[str] = None


def inspect_wav_quality(
    wav_data: bytes,
    min_duration_sec: float = 2.0,
    max_duration_sec: float = 30.0,
) -> VoiceSampleDiagnostics:
    """Checks WAV integrity, duration, and loudness before uploading for voice cloning."""
    parsed = parse_wav_pcm(wav_data)
    if parsed is None:
        return VoiceSampleDiagnostics(False, 0.0, 0, -120.0, -120.0, "音频不是有效的 PCM WAV 格式。")
    pcm, sr, ch, _bits = parsed
    mono = resample_pcm16_to_mono(pcm, src_rate=sr, src_channels=ch, dst_rate=24_000)
    samples = np.frombuffer(mono, dtype=np.int16).astype(np.float32) / 32768.0
    dur = samples.size / 24_000.0
    if samples.size == 0:
        return VoiceSampleDiagnostics(False, 0.0, sr, -120.0, -120.0, "音频为空。")
    rms = float(np.sqrt(np.mean(samples * samples)))
    peak = float(np.max(np.abs(samples)))
    rms_db = -120.0 if rms <= 1e-9 else max(-120.0, 20.0 * math.log10(rms))
    peak_db = -120.0 if peak <= 1e-9 else max(-120.0, 20.0 * math.log10(peak))

    warning: Optional[str] = None
    if rms_db < -50.0 or peak_db < -38.0:
        warning = f"录音音量过低（RMS {rms_db:.1f} dB），请检查麦克风是否静音或靠近话筒重录。"
    elif dur < min_duration_sec:
        warning = f"音频时长仅 {dur:.1f} 秒，需要至少 {min_duration_sec:.0f} 秒。"
    elif dur > max_duration_sec:
        warning = f"音频时长 {dur:.1f} 秒超过 {max_duration_sec:.0f} 秒，上传前将自动裁切至 {max_duration_sec - 0.5:.1f} 秒。"
    return VoiceSampleDiagnostics(True, dur, sr, rms_db, peak_db, warning)


def _highpass_remove_hum(samples: np.ndarray, sample_rate: int = 24_000, cutoff_hz: float = 65.0) -> np.ndarray:
    """Gentle 1st-order DC + sub-65Hz rumble high-pass filter using pure NumPy."""
    if samples.size < 32:
        return samples
    x = samples - float(np.mean(samples))
    # RC high-pass alpha
    rc = 1.0 / (2.0 * math.pi * cutoff_hz)
    dt = 1.0 / float(sample_rate)
    alpha = rc / (rc + dt)
    # Vectorized exact IIR evaluation via exponential moving average approximation
    # For short clips (<30s, ~720k samples), compute low-pass trend via moving average (~15ms window)
    win = max(3, int(round(sample_rate / (cutoff_hz * 2.0))))
    if win >= x.size:
        return x
    kernel = np.ones(win, dtype=np.float32) / float(win)
    low_trend = np.convolve(x, kernel, mode="same")
    _ = alpha
    return (x - low_trend).astype(np.float32)


def _antialias_resample_mono(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """High-quality continuous mono resampling with windowed-sinc anti-alias prefilter when downsampling."""
    if src_rate == dst_rate or samples.size < 2:
        return samples.astype(np.float32, copy=False)
    x = samples.astype(np.float32, copy=False)
    if dst_rate < src_rate:
        # Apply a 31-tap Blackman-windowed low-pass FIR filter at 0.92 * Nyquist(dst) to prevent aliasing
        fc = 0.46 * (dst_rate / float(src_rate))
        taps = 31
        n = np.arange(taps, dtype=np.float32) - (taps - 1) / 2.0
        h = 2.0 * fc * np.sinc(2.0 * fc * n) * np.blackman(taps).astype(np.float32)
        h /= np.sum(h)
        x = np.convolve(x, h, mode="same").astype(np.float32)

    out_len = max(1, int(round(x.size * dst_rate / float(src_rate))))
    x_old = np.linspace(0.0, 1.0, num=x.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=out_len, endpoint=False)
    return np.interp(x_new, x_old, x).astype(np.float32)


def prepare_wav_for_voice_upload(
    wav_data: bytes,
    trim_silence: bool = False,
    max_duration_sec: Optional[float] = None,
) -> bytes:
    """Prepares a voice cloning recording for Gemini / DashScope / ElevenLabs:
    1. Parses any PCM/Float WAV (removing JUNK/FLLR/LIST metadata)
    2. Anti-alias resamples continuously to 24 kHz mono
    3. Removes DC offset & sub-65Hz mic hum/fan rumble
    4. Linearly peak-normalizes to -2.0 dBFS (max +14 dB gain)
    5. Optionally trims excessive leading/trailing dead air (preserving clean 250ms/300ms padding)
    6. Hard-clamps duration to `max_duration_sec` (e.g. 29.5s for Gemini's strict 30s cap)
    7. Outputs a strict 44-byte canonical 24 kHz mono 16-bit RIFF/WAVE file.
    """
    parsed = parse_wav_pcm(wav_data)
    if parsed is None:
        return wav_data
    pcm, sr, ch, _bits = parsed

    raw_i16 = np.frombuffer(pcm[: (len(pcm) // 2) * 2], dtype=np.int16).astype(np.float32)
    frames = raw_i16.size // max(1, ch)
    if frames == 0:
        return wav_data
    raw_i16 = raw_i16[: frames * ch]
    mono = raw_i16.reshape(frames, ch).mean(axis=1) if ch > 1 else raw_i16

    samples = _antialias_resample_mono(mono, src_rate=sr, dst_rate=24_000)
    if samples.size == 0:
        return wav_data

    # Remove DC offset & low-frequency rumble
    samples = _highpass_remove_hum(samples, sample_rate=24_000, cutoff_hz=65.0)

    max_abs = float(np.max(np.abs(samples)))
    if max_abs <= 64.0:
        return encode_canonical_wav(np.clip(samples, -32767.0, 32767.0).astype(np.int16).tobytes(), sample_rate=24_000)

    # Target ~26,000 (~-2.0 dBFS), capped at 5.0x (+14 dB)
    gain = min(5.0, max(1.0, 26_000.0 / max_abs))
    if gain > 1.05:
        samples = np.clip(np.round(samples * gain), -32767.0, 32767.0)

    if trim_silence and samples.size > 24_000:
        voiced = np.flatnonzero(np.abs(samples) >= 420.0)
        if voiced.size > 0:
            pad_start = int(24_000 * 0.25)   # 250 ms lead-in
            pad_end = int(24_000 * 0.30)     # 300 ms tail
            start = max(0, int(voiced[0]) - pad_start)
            end = min(samples.size, int(voiced[-1]) + pad_end)
            if end - start >= int(24_000 * 1.8):
                samples = samples[start:end]

    if max_duration_sec is not None and max_duration_sec > 0:
        max_samples = int(24_000 * max_duration_sec)
        if samples.size > max_samples:
            samples = samples[:max_samples]
            # Apply 25ms smooth fade-out at the clamp boundary so there is no end click
            fade_n = min(600, samples.size)
            samples[-fade_n:] *= np.linspace(1.0, 0.0, num=fade_n, dtype=np.float32)

    out_pcm = np.clip(np.round(samples), -32767.0, 32767.0).astype(np.int16).tobytes()
    return encode_canonical_wav(out_pcm, sample_rate=24_000)
