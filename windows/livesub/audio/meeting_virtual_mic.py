"""Windows Virtual Microphone Manager for direct-to-meeting audio routing (Zoom / Teams / WeMeet / Feishu).

Addresses macOS reference guide B2, B3, B5, and Windows paired-endpoint architecture:
- Pairs Windows output endpoints (e.g. `CABLE Input`) with their meeting mic input counterparts (`CABLE Output`).
- Deprioritizes non-passthrough virtual drivers such as `Steam Streaming Microphone`.
- Performs safe native-format 440Hz loopback verification (`> -40 dBFS` pass) without sample-rate conflicts.
- Detects running meeting apps on Windows and returns tailored microphone selection steps.
"""

from __future__ import annotations

import ctypes
import math
import os
import time
from dataclasses import dataclass
from typing import List, Optional, Set, Tuple

import numpy as np

from livesub.audio.wasapi_engine import AudioDeviceCatalog, _import_pyaudio
from livesub.core.audio_dsp import compute_decibels, resample_pcm16_to_mono
from livesub.core.models import AudioDeviceInfo


@dataclass(frozen=True)
class VirtualMicPair:
    output_device: AudioDeviceInfo        # LiveSub plays here (e.g. CABLE Input)
    input_device: Optional[AudioDeviceInfo]  # Meeting app picks this mic (e.g. CABLE Output)
    display_name: str
    meeting_mic_label: str
    priority: int
    is_non_passthrough: bool = False


_MEETING_PROCESSES = [
    ("wemeetapp.exe", "腾讯会议", "左下角「静音/解除静音」旁 ▲ → 选择麦克风"),
    ("tencentmeeting.exe", "腾讯会议", "左下角「静音/解除静音」旁 ▲ → 选择麦克风"),
    ("zoom.exe", "Zoom", "左下角「静音」旁 ^ → 选择麦克风"),
    ("ms-teams.exe", "Microsoft Teams", "顶部「更多 → 设备设置」→ 麦克风"),
    ("teams.exe", "Microsoft Teams", "顶部「更多 → 设备设置」→ 麦克风"),
    ("feishu.exe", "飞书会议", "底部麦克风旁 ^ → 麦克风设备"),
    ("lark.exe", "Lark / 飞书", "底部麦克风旁 ^ → 麦克风设备"),
    ("dingtalk.exe", "钉钉会议", "底部麦克风旁 ^ → 选择麦克风"),
    ("wxwork.exe", "企业微信", "底部麦克风旁 ^ → 选择麦克风"),
    ("chrome.exe", "Chrome 网页会议", "网页会议设置（Google Meet 等）→ 麦克风"),
    ("msedge.exe", "Edge 网页会议", "网页会议设置 → 麦克风"),
]


class MeetingVirtualMicManager:
    @staticmethod
    def _classify_output(dev: AudioDeviceInfo) -> Optional[Tuple[int, str, bool]]:
        low = dev.name.lower()
        if "steam streaming" in low:
            return (99, f"{dev.name}（⚠️ Steam 非直通驱动，不推荐）", True)
        if "vb-audio" in low or "cable input" in low or "cable-a input" in low or "cable-b input" in low:
            return (1, dev.name, False)
        if "voicemeeter" in low:
            return (2, dev.name, False)
        if "virtual" in low or "blackhole" in low or "loopback" in low or "cable" in low:
            return (3, dev.name, False)
        return None

    @staticmethod
    def _find_paired_input(out_dev: AudioDeviceInfo, inputs: List[AudioDeviceInfo]) -> Optional[AudioDeviceInfo]:
        out_low = out_dev.name.lower()
        # VB-Cable: "CABLE Input (VB-Audio Virtual Cable)" -> "CABLE Output (VB-Audio Virtual Cable)"
        if "cable input" in out_low:
            for d in inputs:
                if "cable output" in d.name.lower():
                    return d
        if "cable-a input" in out_low:
            for d in inputs:
                if "cable-a output" in d.name.lower():
                    return d
        if "cable-b input" in out_low:
            for d in inputs:
                if "cable-b output" in d.name.lower():
                    return d
        if "voicemeeter" in out_low:
            for d in inputs:
                if "voicemeeter" in d.name.lower() and "output" in d.name.lower():
                    return d
        # Generic name swap "input" -> "output" or identical name
        expected = out_low.replace("input", "output")
        for d in inputs:
            if d.name.lower() == expected or d.name.lower() == out_low:
                return d
        return None

    @classmethod
    def discover_pairs(
        cls,
        outputs: List[AudioDeviceInfo],
        inputs: List[AudioDeviceInfo],
    ) -> List[VirtualMicPair]:
        pairs: List[VirtualMicPair] = []
        for out_dev in outputs:
            info = cls._classify_output(out_dev)
            if info is None:
                continue
            prio, label, non_pass = info
            paired_in = cls._find_paired_input(out_dev, inputs)
            mic_label = paired_in.name if paired_in else out_dev.name.replace("Input", "Output")
            pairs.append(
                VirtualMicPair(
                    output_device=out_dev,
                    input_device=paired_in,
                    display_name=label,
                    meeting_mic_label=mic_label,
                    priority=prio,
                    is_non_passthrough=non_pass,
                )
            )
        pairs.sort(key=lambda p: (p.priority, p.output_device.name.lower()))
        return pairs

    @classmethod
    def is_device_matching_virtual_input(
        cls,
        mic_device_id: str,
        meeting_output_id: str,
        outputs: List[AudioDeviceInfo],
        inputs: List[AudioDeviceInfo],
    ) -> bool:
        """Prevents acoustic self-loop when user accidentally sets their real mic to CABLE Output."""
        if not mic_device_id or not meeting_output_id:
            return False
        for pair in cls.discover_pairs(outputs, inputs):
            if pair.output_device.id == meeting_output_id and pair.input_device is not None:
                if pair.input_device.id == mic_device_id:
                    return True
        return False

    @staticmethod
    def _list_windows_process_names_native() -> Set[str]:
        """Enumerates running process names via Win32 CreateToolhelp32Snapshot (zero subprocess,
        zero console window flash, <2ms execution time).
        """
        if os.name != "nt":
            return set()
        try:
            from ctypes import wintypes

            TH32CS_SNAPPROCESS = 0x00000002
            INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

            class PROCESSENTRY32W(ctypes.Structure):
                _fields_ = [
                    ("dwSize", wintypes.DWORD),
                    ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                    ("th32ModuleID", wintypes.DWORD),
                    ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD),
                    ("szExeFile", wintypes.WCHAR * 260),
                ]

            kernel32 = ctypes.windll.kernel32
            snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
            if not snap or snap == INVALID_HANDLE_VALUE:
                return set()
            names: Set[str] = set()
            try:
                entry = PROCESSENTRY32W()
                entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
                    while True:
                        exe = str(entry.szExeFile).strip().lower()
                        if exe:
                            names.add(exe)
                        if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                            break
            finally:
                kernel32.CloseHandle(snap)
            return names
        except Exception:
            return set()

    @classmethod
    def detect_running_meeting_apps(cls) -> List[Tuple[str, str]]:
        """Returns list of `(app_display_name, mic_guide_step)` for currently running meeting apps on Windows."""
        if os.name != "nt":
            return []
        running = cls._list_windows_process_names_native()
        if not running:
            return []

        found: List[Tuple[str, str]] = []
        seen = set()
        for proc, name, guide in _MEETING_PROCESSES:
            if proc in running and name not in seen:
                seen.add(name)
                found.append((name, guide))
        return found

    @classmethod
    def run_loopback_test(cls, output_device_id: str) -> Tuple[bool, float, str]:
        """Plays a brief 440Hz tone to `output_device_id` (e.g. CABLE Input) while reading from its
        paired input (`CABLE Output`) using each endpoint's own native rate/channels (prevents B3 crashes).
        Returns `(passed, peak_db, human_message)`.
        """
        pyaudio = _import_pyaudio()
        if pyaudio is None:
            return False, -120.0, "未安装 PyAudioWPatch，无法执行回环测试。"

        _lb, inputs, outputs = AudioDeviceCatalog.list_devices()
        pairs = cls.discover_pairs(outputs, inputs)
        pair = next((p for p in pairs if p.output_device.id == output_device_id), None)
        if pair is None:
            return False, -120.0, "未找到所选虚拟声卡输出设备，请先刷新设备列表。"
        if pair.is_non_passthrough:
            return False, -120.0, "Steam Streaming Microphone 仅在 Steam 串流时工作，无法作为会议虚拟麦；请安装免费 VB-Cable。"
        if pair.input_device is None:
            return False, -120.0, f"找到了输出端「{pair.output_device.name}」，但未检测到对应的输入端（如 CABLE Output），请检查 Windows 声音设置是否禁用了该录制设备。"

        out_dev = pair.output_device
        in_dev = pair.input_device
        pa = pyaudio.PyAudio()
        in_stream = None
        out_stream = None
        captured: List[bytes] = []

        try:
            in_ch = max(1, min(2, in_dev.channels))
            out_ch = max(1, min(2, out_dev.channels))
            in_rate = max(16_000, in_dev.default_sample_rate)
            out_rate = max(16_000, out_dev.default_sample_rate)

            def _in_cb(in_data: bytes, _fc: int, _ti: object, _st: int):
                if in_data:
                    captured.append(in_data)
                return None, pyaudio.paContinue

            # Open input first using its OWN native sample rate/channels
            in_stream = pa.open(
                format=pyaudio.paInt16,
                channels=in_ch,
                rate=in_rate,
                input=True,
                input_device_index=in_dev.index,
                frames_per_buffer=max(512, int(in_rate * 0.04)),
                stream_callback=_in_cb,
            )
            in_stream.start_stream()

            # Generate 0.45s 440Hz test tone at output device's OWN native sample rate/channels
            dur = 0.45
            n = int(out_rate * dur)
            t = np.arange(n, dtype=np.float32) / float(out_rate)
            tone = (np.sin(2.0 * math.pi * 440.0 * t) * 16_000.0).astype(np.int16)
            if out_ch == 2:
                tone_bytes = np.repeat(tone[:, None], 2, axis=1).reshape(-1).tobytes()
            else:
                tone_bytes = tone.tobytes()

            out_stream = pa.open(
                format=pyaudio.paInt16,
                channels=out_ch,
                rate=out_rate,
                output=True,
                output_device_index=out_dev.index,
                frames_per_buffer=max(512, int(out_rate * 0.04)),
            )
            out_stream.write(tone_bytes)
            time.sleep(0.15)
        except Exception as exc:
            return False, -120.0, f"回环测试执行失败：{exc}"
        finally:
            for st in (out_stream, in_stream):
                if st is not None:
                    try:
                        st.stop_stream()
                        st.close()
                    except Exception:
                        pass
            pa.terminate()

        if not captured:
            return False, -120.0, f"未从「{in_dev.name}」收到音频帧，请检查 Windows 麦克风权限或设备音量。"

        pcm16k = resample_pcm16_to_mono(b"".join(captured), src_rate=in_rate, src_channels=in_ch, dst_rate=16_000)
        peak_db = compute_decibels(pcm16k)
        if peak_db > -40.0:
            return (
                True,
                peak_db,
                f"回环自检通过！（峰值 {peak_db:.1f} dBFS）会议软件将麦克风选为「{in_dev.name}」即可清晰收到你的外语同传。",
            )
        return (
            False,
            peak_db,
            f"回环信号过弱（{peak_db:.1f} dBFS ≤ -40 dB）：请检查 Windows 声音控制面板中「{out_dev.name}」与「{in_dev.name}」是否静音。",
        )
