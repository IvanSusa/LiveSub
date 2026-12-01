"""Windows WASAPI Loopback system audio capture, microphone capture, continuous ring-buffer
PCM playback, and 24 kHz canonical WAV voice sample recorder using PyAudioWPatch.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable, List, Optional, Tuple

import numpy as np

from livesub.core.audio_dsp import (
    AudioChunkGate,
    AudioSampleRingBuffer,
    compute_decibels,
    encode_canonical_wav,
    normalize_db_level,
    parse_wav_pcm,
    resample_pcm16_to_mono,
)
from livesub.core.logger import LiveSubLogger
from livesub.core.models import AudioDeviceInfo


def _import_pyaudio() -> Any:
    try:
        import pyaudiowpatch as pyaudio  # type: ignore[import-not-found]
        return pyaudio
    except ImportError:
        try:
            import pyaudio  # type: ignore[import-not-found]
            return pyaudio
        except ImportError:
            return None


_VIRTUAL_KEYWORDS = ("vb-audio", "cable", "voicemeeter", "virtual", "blackhole", "loopback", "steam streaming")
_NON_PASSTHROUGH_VIRTUAL_KEYWORDS = ("steam streaming",)
_HEADPHONE_KEYWORDS = ("headphone", "headset", "airpods", "earbuds", "buds", "耳机", "earphone", "bluetooth", "hands-free")


def is_likely_virtual_device(device_name: str) -> bool:
    low = (device_name or "").lower()
    return any(k in low for k in _VIRTUAL_KEYWORDS) and not any(k in low for k in _NON_PASSTHROUGH_VIRTUAL_KEYWORDS)


def is_likely_headphones(device_name: str) -> bool:
    """Returns True for headphones/headsets OR passthrough virtual audio cables (B5 fix: virtual cables
    route inside software with zero room speaker echo).
    """
    low = (device_name or "").lower()
    return any(k in low for k in _HEADPHONE_KEYWORDS) or is_likely_virtual_device(device_name)


class AudioDeviceCatalog:
    """Enumerates Windows WASAPI loopback devices, microphones, and output devices."""

    @staticmethod
    def list_devices() -> Tuple[List[AudioDeviceInfo], List[AudioDeviceInfo], List[AudioDeviceInfo]]:
        """Returns `(loopback_devices, input_mics, output_devices)`."""
        pyaudio = _import_pyaudio()
        if pyaudio is None:
            return [], [], []

        pa = pyaudio.PyAudio()
        loopbacks: List[AudioDeviceInfo] = []
        mics: List[AudioDeviceInfo] = []
        outputs: List[AudioDeviceInfo] = []

        try:
            default_in_idx = -1
            default_out_idx = -1
            default_loopback_idx = -1
            try:
                default_in_idx = int(pa.get_default_input_device_info()["index"])
            except Exception:
                pass
            try:
                default_out_idx = int(pa.get_default_output_device_info()["index"])
            except Exception:
                pass
            try:
                if hasattr(pa, "get_default_wasapi_loopback"):
                    default_loopback_idx = int(pa.get_default_wasapi_loopback()["index"])
            except Exception:
                pass

            # Prefer WASAPI host API on Windows when available
            wasapi_host_idx: Optional[int] = None
            try:
                if hasattr(pyaudio, "paWASAPI"):
                    wasapi_host_idx = int(pa.get_host_api_info_by_type(pyaudio.paWASAPI)["index"])
            except Exception:
                wasapi_host_idx = None

            count = pa.get_device_count()
            for idx in range(count):
                try:
                    info = pa.get_device_info_by_index(idx)
                except Exception:
                    continue

                # Filter to WASAPI devices when WASAPI is present so device lists aren't duplicated 3x
                if wasapi_host_idx is not None and int(info.get("hostApi", -1)) != wasapi_host_idx:
                    continue

                name = str(info.get("name", f"Device {idx}")).strip()
                in_ch = int(info.get("maxInputChannels", 0))
                out_ch = int(info.get("maxOutputChannels", 0))
                sr = int(info.get("defaultSampleRate", 48_000))
                is_lb = bool(info.get("isLoopbackDevice", False))
                is_virt = any(k in name.lower() for k in _VIRTUAL_KEYWORDS)

                if is_lb and in_ch > 0:
                    loopbacks.append(
                        AudioDeviceInfo(
                            id=f"lb:{name}",
                            index=idx,
                            name=name,
                            channels=in_ch,
                            default_sample_rate=sr,
                            is_input=True,
                            is_output=False,
                            is_loopback=True,
                            is_default=(idx == default_loopback_idx),
                            is_virtual=is_virt,
                        )
                    )
                elif in_ch > 0:
                    mics.append(
                        AudioDeviceInfo(
                            id=f"in:{name}",
                            index=idx,
                            name=name,
                            channels=in_ch,
                            default_sample_rate=sr,
                            is_input=True,
                            is_output=False,
                            is_loopback=False,
                            is_default=(idx == default_in_idx),
                            is_virtual=is_virt,
                        )
                    )

                if out_ch > 0 and not is_lb:
                    outputs.append(
                        AudioDeviceInfo(
                            id=f"out:{name}",
                            index=idx,
                            name=name,
                            channels=out_ch,
                            default_sample_rate=sr,
                            is_input=False,
                            is_output=True,
                            is_loopback=False,
                            is_default=(idx == default_out_idx),
                            is_virtual=is_virt,
                        )
                    )
        finally:
            pa.terminate()

        return loopbacks, mics, outputs

    @classmethod
    def resolve_device(
        cls,
        device_id: str,
        want_loopback: bool = False,
        want_output: bool = False,
    ) -> Optional[AudioDeviceInfo]:
        loopbacks, mics, outputs = cls.list_devices()
        if want_output:
            pool = outputs
        elif want_loopback:
            pool = loopbacks + mics
        else:
            pool = mics

        if device_id:
            for d in pool:
                if d.id == device_id:
                    return d
        for d in pool:
            if d.is_default:
                return d
        return pool[0] if pool else None


ChunkCallback = Callable[[bytes], None]
LevelCallback = Callable[[float, bool], None]


class AudioCaptureStream:
    """Captures Windows WASAPI Loopback (system/meeting audio) OR Microphone audio
    and emits gated 100ms 16 kHz Int16 mono PCM chunks.
    """

    def __init__(self, is_loopback: bool = False, silence_gate_enabled: bool = True, silence_threshold_db: float = -48.0) -> None:
        self.is_loopback = is_loopback
        self._gate = AudioChunkGate(
            silence_gate_enabled=silence_gate_enabled,
            silence_threshold_db=silence_threshold_db,
        )
        self._lock = threading.Lock()
        self._pa: Any = None
        self._stream: Any = None
        self._device_name: str = ""

    @property
    def active_device_name(self) -> str:
        with self._lock:
            return self._device_name

    def update_gate(self, enabled: bool, threshold_db: float) -> None:
        self._gate.update_settings(enabled, threshold_db)

    def start(
        self,
        device_id: str,
        on_chunk: ChunkCallback,
        on_level: LevelCallback,
        on_raw_pcm16k: Optional[ChunkCallback] = None,
    ) -> str:
        """Starts audio capture. Returns the human-readable name of the opened device."""
        self.stop()
        pyaudio = _import_pyaudio()
        if pyaudio is None:
            raise RuntimeError("未安装 PyAudioWPatch，请先运行 pip install PyAudioWPatch。")

        dev = AudioDeviceCatalog.resolve_device(
            device_id=device_id,
            want_loopback=self.is_loopback,
            want_output=False,
        )
        if dev is None:
            kind = "系统声音回采 (WASAPI Loopback)" if self.is_loopback else "麦克风"
            raise RuntimeError(f"未找到可用的{kind}设备，请检查 Windows 音频设置。")

        pa = pyaudio.PyAudio()
        channels = max(1, min(2, dev.channels))
        self._gate.reset()

        # Try device's native sample rate first, then common Windows WASAPI fallback rates (B3/B4 fix)
        candidate_rates: List[int] = []
        for r in (max(8_000, dev.default_sample_rate), 48_000, 44_100, 16_000):
            if r not in candidate_rates:
                candidate_rates.append(r)

        stream = None
        sample_rate = candidate_rates[0]
        last_exc: Optional[Exception] = None

        for cand_rate in candidate_rates:
            frames_per_buffer = max(512, int(cand_rate * 0.04))  # 40ms callback cadence

            def _make_cb(active_rate: int):
                def _callback(in_data: bytes, _frame_count: int, _time_info: Any, _status: int) -> Tuple[None, int]:
                    if in_data:
                        pcm16k = resample_pcm16_to_mono(
                            in_data,
                            src_rate=active_rate,
                            src_channels=channels,
                            dst_rate=16_000,
                        )
                        if pcm16k:
                            if on_raw_pcm16k is not None:
                                on_raw_pcm16k(pcm16k)
                            gated = self._gate.push(pcm16k)
                            on_level(gated.normalized_level, gated.is_speaking)
                            for chunk in gated.chunks_to_send:
                                on_chunk(chunk)
                    return None, pyaudio.paContinue

                return _callback

            try:
                stream = pa.open(
                    format=pyaudio.paInt16,
                    channels=channels,
                    rate=cand_rate,
                    input=True,
                    input_device_index=dev.index,
                    frames_per_buffer=frames_per_buffer,
                    stream_callback=_make_cb(cand_rate),
                )
                stream.start_stream()
                sample_rate = cand_rate
                break
            except Exception as exc:
                last_exc = exc
                stream = None

        if stream is None:
            pa.terminate()
            raise RuntimeError(f"无法打开音频设备「{dev.name}」：{last_exc}") from last_exc

        with self._lock:
            self._pa = pa
            self._stream = stream
            self._device_name = dev.name

        LiveSubLogger.log(
            "AudioCapture",
            f"started {'loopback' if self.is_loopback else 'mic'} device='{dev.name}' rate={sample_rate} ch={channels}",
        )
        return dev.name

    def stop(self) -> None:
        with self._lock:
            stream = self._stream
            pa = self._pa
            self._stream = None
            self._pa = None
            self._device_name = ""
        if stream is not None:
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass
        if pa is not None:
            try:
                pa.terminate()
            except Exception:
                pass
        self._gate.reset()


class PCMStreamPlayer:
    """Continuous callback-driven 24 kHz mono PCM output player with catch-up rate and hold support."""

    def __init__(
        self,
        on_activity_changed: Optional[Callable[[bool], None]] = None,
        prebuffer_seconds: float = 0.24,
    ) -> None:
        self._ring = AudioSampleRingBuffer(
            capacity_samples=24_000 * 60,
            prebuffer_samples=max(256, int(24_000 * prebuffer_seconds)),
            sample_rate=24_000,
        )
        self._lock = threading.Lock()
        self._on_activity_changed = on_activity_changed
        self._enabled = False
        self._volume = 0.90
        self._output_device_id = ""
        self._pa: Any = None
        self._stream: Any = None
        self._out_rate = 24_000
        self._out_channels = 1
        self._is_playing = False
        self._last_audible_monotonic = 0.0
        self._hold_until_monotonic = 0.0

    @property
    def is_actively_playing(self) -> bool:
        with self._lock:
            return self._is_playing

    @property
    def seconds_since_audible_output(self) -> float:
        with self._lock:
            if self._last_audible_monotonic <= 0:
                return float("inf")
            return max(0.0, time.monotonic() - self._last_audible_monotonic)

    def hold_playback(self, seconds: float) -> None:
        with self._lock:
            self._hold_until_monotonic = max(self._hold_until_monotonic, time.monotonic() + seconds)

    def set_enabled(self, enabled: bool, volume: float, output_device_id: str = "") -> None:
        need_restart = False
        with self._lock:
            if self._output_device_id != output_device_id and enabled:
                need_restart = True
            self._volume = max(0.0, min(1.0, volume))
            self._output_device_id = output_device_id
            was_enabled = self._enabled
            self._enabled = enabled
            if not enabled:
                self._ring.clear()
                self._is_playing = False

        if not enabled:
            self._close_stream()
            if was_enabled and self._on_activity_changed:
                self._on_activity_changed(False)
            return

        if need_restart or self._stream is None:
            self._open_stream(output_device_id)

    def enqueue_pcm24k_int16(self, pcm_bytes: bytes) -> None:
        with self._lock:
            if not self._enabled:
                return
            if self._stream is None:
                dev_id = self._output_device_id
            else:
                dev_id = None
        if dev_id is not None:
            self._open_stream(dev_id)
        self._ring.write_pcm16(pcm_bytes)

    def enqueue_wav_bytes(self, wav_data: bytes) -> None:
        parsed = parse_wav_pcm(wav_data)
        if parsed is None:
            return
        pcm, sr, ch, bits = parsed
        if bits != 16:
            return
        pcm24k = resample_pcm16_to_mono(pcm, src_rate=sr, src_channels=ch, dst_rate=24_000)
        if pcm24k:
            self.enqueue_pcm24k_int16(pcm24k)
            self.flush_stream_tail()

    def flush_stream_tail(self) -> None:
        self._ring.mark_flush()

    def flush(self) -> None:
        self._ring.clear()
        with self._lock:
            was = self._is_playing
            self._is_playing = False
        if was and self._on_activity_changed:
            self._on_activity_changed(False)

    def stop(self) -> None:
        self.set_enabled(False, self._volume, self._output_device_id)

    def _open_stream(self, output_device_id: str) -> None:
        self._close_stream()
        pyaudio = _import_pyaudio()
        if pyaudio is None:
            return

        dev = AudioDeviceCatalog.resolve_device(output_device_id, want_output=True)
        if dev is None:
            return

        pa = pyaudio.PyAudio()
        out_rate = max(16_000, dev.default_sample_rate)
        out_channels = max(1, min(2, dev.channels))
        frames_per_buffer = max(512, int(out_rate * 0.03))  # 30ms continuous output

        def _callback(_in: Any, frame_count: int, _time_info: Any, _status: int) -> Tuple[bytes, int]:
            now = time.monotonic()
            with self._lock:
                enabled = self._enabled
                vol = self._volume
                held = now < self._hold_until_monotonic

            if not enabled or held:
                self._notify_playing(False)
                return bytes(frame_count * out_channels * 2), pyaudio.paContinue

            # Convert requested output frames at out_rate -> equivalent 24kHz source frames
            src_frames = max(1, int(round(frame_count * 24_000.0 / out_rate)))
            rate = self._ring.recommended_catchup_rate()
            mono_24k, has_audio, _drained = self._ring.read(src_frames, volume=vol, rate=rate)

            if not has_audio:
                self._notify_playing(False)
                return bytes(frame_count * out_channels * 2), pyaudio.paContinue

            with self._lock:
                self._last_audible_monotonic = now
            self._notify_playing(True)

            if out_rate != 24_000:
                x_old = np.linspace(0.0, 1.0, num=mono_24k.size, endpoint=False)
                x_new = np.linspace(0.0, 1.0, num=frame_count, endpoint=False)
                mono_out = np.interp(x_new, x_old, mono_24k).astype(np.float32)
            else:
                mono_out = mono_24k[:frame_count]
                if mono_out.size < frame_count:
                    padded = np.zeros(frame_count, dtype=np.float32)
                    padded[: mono_out.size] = mono_out
                    mono_out = padded

            int16_mono = np.clip(mono_out * 32767.0, -32768.0, 32767.0).astype(np.int16)
            if out_channels == 2:
                stereo = np.repeat(int16_mono[:, None], 2, axis=1).reshape(-1)
                return stereo.tobytes(), pyaudio.paContinue
            return int16_mono.tobytes(), pyaudio.paContinue

        try:
            opened = False
            last_err: Optional[Exception] = None
            for cand_rate in dict.fromkeys((out_rate, 48_000, 44_100, 24_000)):
                try:
                    out_rate = cand_rate
                    frames_per_buffer = max(512, int(out_rate * 0.03))
                    stream = pa.open(
                        format=pyaudio.paInt16,
                        channels=out_channels,
                        rate=out_rate,
                        output=True,
                        output_device_index=dev.index,
                        frames_per_buffer=frames_per_buffer,
                        stream_callback=_callback,
                    )
                    stream.start_stream()
                    opened = True
                    break
                except Exception as exc:
                    last_err = exc
            if not opened:
                raise last_err or RuntimeError("无法打开输出音频流")
            with self._lock:
                self._pa = pa
                self._stream = stream
                self._out_rate = out_rate
                self._out_channels = out_channels
            LiveSubLogger.log("PCMPlayer", f"opened output '{dev.name}' rate={out_rate} ch={out_channels}")
        except Exception as exc:
            pa.terminate()
            LiveSubLogger.log("PCMPlayer", f"failed opening output '{dev.name}': {exc}")

    def _notify_playing(self, playing: bool) -> None:
        changed = False
        with self._lock:
            if self._is_playing != playing:
                self._is_playing = playing
                changed = True
        if changed and self._on_activity_changed:
            self._on_activity_changed(playing)

    def _close_stream(self) -> None:
        with self._lock:
            stream = self._stream
            pa = self._pa
            self._stream = None
            self._pa = None
        if stream is not None:
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass
        if pa is not None:
            try:
                pa.terminate()
            except Exception:
                pass


class VoiceSampleRecorder:
    """Records raw native PCM and resamples continuously to a clean 24 kHz mono 16-bit canonical WAV.
    Avoids chunk-boundary resampling discontinuities that can degrade speaker/consent verification.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pa: Any = None
        self._stream: Any = None
        self._output_path: Optional[Path] = None
        self._raw_chunks: List[bytes] = []
        self._native_rate = 48_000
        self._native_channels = 1
        self._total_native_frames = 0

    @property
    def is_recording(self) -> bool:
        with self._lock:
            return self._stream is not None

    @property
    def recorded_seconds(self) -> float:
        with self._lock:
            return self._total_native_frames / float(max(1, self._native_rate))

    def start(
        self,
        device_id: str,
        output_path: Path,
        on_level: Callable[[float], None],
    ) -> Tuple[str, bool]:
        """Returns `(used_device_name, fell_back_to_default)`."""
        self.stop()
        pyaudio = _import_pyaudio()
        if pyaudio is None:
            raise RuntimeError("未安装 PyAudioWPatch，无法录制音频。")

        _, mics, _ = AudioDeviceCatalog.list_devices()
        matched = next((m for m in mics if device_id and m.id == device_id), None)
        fell_back = bool(device_id) and matched is None
        dev = matched or next((m for m in mics if m.is_default), mics[0] if mics else None)
        if dev is None:
            raise RuntimeError("未检测到可用麦克风，请检查 Windows 麦克风连接与权限。")

        pa = pyaudio.PyAudio()
        channels = max(1, min(2, dev.channels))
        rate = max(8_000, dev.default_sample_rate)

        with self._lock:
            self._output_path = output_path
            self._raw_chunks = []
            self._native_rate = rate
            self._native_channels = channels
            self._total_native_frames = 0

        def _cb(in_data: bytes, _fc: int, _ti: Any, _st: int) -> Tuple[None, int]:
            if in_data:
                frame_bytes = channels * 2
                frames = len(in_data) // max(1, frame_bytes)
                if frames > 0:
                    trimmed = in_data[: frames * frame_bytes]
                    with self._lock:
                        self._raw_chunks.append(trimmed)
                        self._total_native_frames += frames
                    on_level(normalize_db_level(compute_decibels(trimmed)))
            return None, pyaudio.paContinue

        try:
            stream = pa.open(
                format=pyaudio.paInt16,
                channels=channels,
                rate=rate,
                input=True,
                input_device_index=dev.index,
                frames_per_buffer=max(512, int(rate * 0.05)),
                stream_callback=_cb,
            )
            stream.start_stream()
        except Exception as exc:
            pa.terminate()
            raise RuntimeError(f"麦克风录音启动失败：{exc}") from exc

        with self._lock:
            self._pa = pa
            self._stream = stream
        LiveSubLogger.log("VoiceSample", f"started mic='{dev.name}' fellBack={fell_back} rate={rate} ch={channels}")
        return dev.name, fell_back

    def stop(self) -> float:
        with self._lock:
            stream = self._stream
            pa = self._pa
            out_path = self._output_path
            chunks = list(self._raw_chunks)
            native_rate = self._native_rate
            native_channels = self._native_channels
            seconds = self._total_native_frames / float(max(1, native_rate))
            self._stream = None
            self._pa = None
            self._raw_chunks = []
            self._total_native_frames = 0
        if stream is not None:
            try:
                stream.stop_stream()
                stream.close()
            except Exception:
                pass
        if pa is not None:
            try:
                pa.terminate()
            except Exception:
                pass
        if out_path is not None and chunks:
            from livesub.core.audio_dsp import prepare_wav_for_voice_upload

            out_path.parent.mkdir(parents=True, exist_ok=True)
            # Pack native-rate mono PCM and run full continuous anti-alias resample + hum removal -> 24 kHz WAV
            raw_pcm = b"".join(chunks)
            raw_i16 = np.frombuffer(raw_pcm[: (len(raw_pcm) // 2) * 2], dtype=np.int16)
            frames = raw_i16.size // max(1, native_channels)
            if frames > 0:
                if native_channels > 1:
                    mono_native = (
                        raw_i16[: frames * native_channels]
                        .reshape(frames, native_channels)
                        .astype(np.float32)
                        .mean(axis=1)
                    )
                    mono_native_bytes = np.clip(mono_native, -32768.0, 32767.0).astype(np.int16).tobytes()
                else:
                    mono_native_bytes = raw_i16[:frames].tobytes()
                raw_wav = encode_canonical_wav(mono_native_bytes, sample_rate=native_rate)
                clean_wav = prepare_wav_for_voice_upload(raw_wav, trim_silence=False)
                out_path.write_bytes(clean_wav)
                LiveSubLogger.log(
                    "VoiceSample",
                    f"saved {out_path.name} ({seconds:.2f}s, native={native_rate}Hz/{native_channels}ch, {len(clean_wav)} bytes)",
                )
        return seconds


def detect_virtual_cable_outputs(outputs: List[AudioDeviceInfo]) -> List[AudioDeviceInfo]:
    """Returns virtual audio output devices (e.g. VB-Cable Input, VoiceMeeter) suitable for routing TTS into meetings."""
    return [d for d in outputs if d.is_virtual]
