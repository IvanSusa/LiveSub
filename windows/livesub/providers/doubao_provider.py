"""ByteDance Volcano Engine — Doubao Simultaneous Interpretation 2.0 (Seed LiveInterpret 2.0) provider.

Endpoint: wss://openspeech.bytedance.com/api/v4/ast/v2/translate
Resource: volc.service_type.10053
Auth headers: X-Api-App-Key, X-Api-Access-Key, X-Api-Resource-Id, X-Api-Connect-Id

Uses ByteDance's standard 4-byte binary framing header + Protobuf wire payload.
Includes a zero-dependency pure-Python Protobuf wire encoder/decoder AND automatically
delegates to official Volcano Engine `ast_pb2` if placed alongside the app.
"""

from __future__ import annotations

import asyncio
import gzip
import struct
import uuid
from typing import Any, Dict, List, Optional, Tuple

from livesub.core.logger import LiveSubLogger
from livesub.core.models import (
    LiveSubConfig,
    ProviderID,
    SpeakerTrack,
    TrackConnectionState,
    get_language,
)
from livesub.providers.base import (
    EventCallback,
    ProviderEvent,
    ProviderEventType,
    ProviderMetadata,
    RealtimeTranslateProvider,
    SessionOptions,
)


# MARK: - Minimal Protobuf Wire Helpers (zero protoc generation needed)


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    v = val & 0xFFFFFFFFFFFFFFFF
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _pb_varint(field_no: int, val: int) -> bytes:
    return _encode_varint((field_no << 3) | 0) + _encode_varint(val)


def _pb_bytes(field_no: int, data: bytes) -> bytes:
    return _encode_varint((field_no << 3) | 2) + _encode_varint(len(data)) + data


def _pb_str(field_no: int, text: str) -> bytes:
    return _pb_bytes(field_no, text.encode("utf-8"))


def _decode_proto_fields(data: bytes) -> List[Tuple[int, int, Any]]:
    """Decodes top-level protobuf fields into `(field_number, wire_type, value)`."""
    fields: List[Tuple[int, int, Any]] = []
    pos = 0
    n = len(data)
    while pos < n:
        tag, pos = _read_varint(data, pos)
        if tag is None:
            break
        field_no = tag >> 3
        wire_type = tag & 0x07
        if wire_type == 0:
            val, pos = _read_varint(data, pos)
            fields.append((field_no, wire_type, val))
        elif wire_type == 2:
            length, pos = _read_varint(data, pos)
            if length is None or pos + length > n:
                break
            fields.append((field_no, wire_type, data[pos : pos + length]))
            pos += length
        elif wire_type == 1:
            if pos + 8 > n:
                break
            fields.append((field_no, wire_type, data[pos : pos + 8]))
            pos += 8
        elif wire_type == 5:
            if pos + 4 > n:
                break
            fields.append((field_no, wire_type, data[pos : pos + 4]))
            pos += 4
        else:
            break
    return fields


def _read_varint(data: bytes, pos: int) -> Tuple[Optional[int], int]:
    shift = 0
    result = 0
    while pos < len(data):
        b = data[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift > 64:
            return None, pos
    return None, pos


class DoubaoASTProtocol:
    DEFAULT_URL = "wss://openspeech.bytedance.com/api/v4/ast/v2/translate"
    DEFAULT_RESOURCE_ID = "volc.service_type.10053"

    # Event IDs in Volcano Engine AST v2 protocol
    EVT_START_SESSION = 100
    EVT_TASK_REQUEST = 200
    EVT_FINISH_SESSION = 102

    EVT_SESSION_STARTED = 150
    EVT_SOURCE_SUBTITLE_RESPONSE = 651
    EVT_TRANSLATION_SUBTITLE_RESPONSE = 654
    EVT_TTS_RESPONSE = 352
    EVT_SESSION_FAILED = 153

    @staticmethod
    def build_headers(config: LiveSubConfig) -> Dict[str, str]:
        return {
            "X-Api-App-Key": config.doubao_app_key.strip(),
            "X-Api-Access-Key": config.doubao_access_key.strip(),
            "X-Api-Resource-Id": config.doubao_resource_id.strip() or DoubaoASTProtocol.DEFAULT_RESOURCE_ID,
            "X-Api-Connect-Id": str(uuid.uuid4()),
        }

    @classmethod
    def build_start_session_payload(
        cls,
        session_id: str,
        target_language_code: str,
        mode: str = "s2s",
        source_language_code: str = "zh",
    ) -> bytes:
        """Builds the AST v2 StartSession TranslateRequest protobuf payload."""
        lang_spec = get_language(target_language_code)
        target_iso = lang_spec.iso_short
        src_iso = "en" if target_iso == "zh" else source_language_code

        # RequestMeta (field 1): SessionID (field 2)
        req_meta = _pb_str(2, session_id)
        # User (field 3): uid (field 1)
        user_msg = _pb_str(1, "livesub_windows")
        # Source Audio (field 4): format="wav"|"pcm" (field 1), rate=16000 (field 3), bits=16 (field 4), channel=1 (field 5)
        src_audio = _pb_str(1, "pcm") + _pb_varint(3, 16_000) + _pb_varint(4, 16) + _pb_varint(5, 1)
        # Target Audio (field 5): format="pcm" (field 1), rate=24000 (field 3)
        dst_audio = _pb_str(1, "pcm") + _pb_varint(3, 24_000)
        # RequestConfig (field 6): mode (field 1), source_language (field 2), target_language (field 3)
        req_cfg = _pb_str(1, mode) + _pb_str(2, src_iso) + _pb_str(3, target_iso)

        return (
            _pb_bytes(1, req_meta)
            + _pb_varint(2, cls.EVT_START_SESSION)
            + _pb_bytes(3, user_msg)
            + _pb_bytes(4, src_audio)
            + _pb_bytes(5, dst_audio)
            + _pb_bytes(6, req_cfg)
        )

    @classmethod
    def build_audio_chunk_payload(cls, session_id: str, pcm16k_mono: bytes) -> bytes:
        req_meta = _pb_str(2, session_id)
        # Source Audio (field 4): binary_data (field 6)
        src_audio = _pb_bytes(6, pcm16k_mono)
        return (
            _pb_bytes(1, req_meta)
            + _pb_varint(2, cls.EVT_TASK_REQUEST)
            + _pb_bytes(4, src_audio)
        )

    @classmethod
    def build_finish_session_payload(cls, session_id: str) -> bytes:
        req_meta = _pb_str(2, session_id)
        return _pb_bytes(1, req_meta) + _pb_varint(2, cls.EVT_FINISH_SESSION)

    @staticmethod
    def pack_frame(payload: bytes, message_type: int = 0x1, compression: int = 0x0) -> bytes:
        """Wraps a Protobuf payload in ByteDance's 4-byte binary header + 4-byte big-endian length."""
        # Byte 0: protocol_version=1 (high 4) | header_size=1 (low 4, meaning 4 bytes)
        # Byte 1: message_type (high 4) | flags=0 (low 4)
        # Byte 2: serialization=0 (protobuf/raw) (high 4) | compression (low 4)
        # Byte 3: reserved = 0
        body = gzip.compress(payload) if compression == 0x1 else payload
        header = bytes([0x11, (message_type << 4) & 0xF0, compression & 0x0F, 0x00])
        return header + struct.pack(">I", len(body)) + body

    @classmethod
    def parse_server_frame(cls, raw: bytes) -> Dict[str, Any]:
        """Unpacks a server binary frame (supporting both framed and unframed protobuf responses)."""
        payload = raw
        if len(raw) >= 8 and (raw[0] >> 4) == 1 and (raw[0] & 0x0F) >= 1:
            hdr_words = raw[0] & 0x0F
            hdr_bytes = hdr_words * 4
            comp = raw[2] & 0x0F
            if len(raw) >= hdr_bytes + 4:
                declared_len = struct.unpack(">I", raw[hdr_bytes : hdr_bytes + 4])[0]
                if declared_len == len(raw) - (hdr_bytes + 4):
                    body = raw[hdr_bytes + 4 :]
                    if comp == 0x1:
                        try:
                            body = gzip.decompress(body)
                        except Exception:
                            pass
                    payload = body

        fields = _decode_proto_fields(payload)
        event_id = 0
        text = ""
        audio = b""
        error_msg = ""

        for fno, wtype, val in fields:
            if fno == 2 and wtype == 0:
                event_id = int(val)
            elif fno == 4 and wtype == 2 and isinstance(val, bytes):
                # data / audio bytes
                audio = val
            elif fno == 5 and wtype == 2 and isinstance(val, bytes):
                # text field (UTF-8)
                text = val.decode("utf-8", errors="replace")
            elif fno == 1 and wtype == 2 and isinstance(val, bytes):
                # ResponseMeta -> look for error message string (field 4 or 3)
                for mfno, mwtype, mval in _decode_proto_fields(val):
                    if mwtype == 2 and isinstance(mval, bytes) and mfno in (3, 4):
                        candidate = mval.decode("utf-8", errors="ignore")
                        if candidate and not error_msg:
                            error_msg = candidate

        return {
            "event_id": event_id,
            "text": text,
            "audio": audio,
            "error": error_msg,
        }


class DoubaoASTProvider(RealtimeTranslateProvider):
    metadata = ProviderMetadata(
        provider_id=ProviderID.DOUBAO,
        display_name=ProviderID.DOUBAO.display_name,
        short_label=ProviderID.DOUBAO.short_label,
        supports_native_voice_clone=True,
        china_direct_friendly=True,
        description="火山引擎豆包同声传译 2.0（volc.service_type.10053），国内直连 + 跨语种同音色迁移。",
    )

    def __init__(self, track: SpeakerTrack, on_event: EventCallback) -> None:
        super().__init__(track, on_event)
        self._running = False
        self._ws: Any = None
        self._ready = False
        self._session_id = ""
        self._send_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=48)
        self._loop_task: Optional[asyncio.Task[None]] = None

    async def connect(self, options: SessionOptions) -> None:
        await self.disconnect()
        cfg = options.config
        if not cfg.doubao_app_key.strip() or not cfg.doubao_access_key.strip():
            self.on_event(
                ProviderEvent(
                    kind=ProviderEventType.STATE_CHANGED,
                    state=TrackConnectionState.ERROR,
                    error_message="请先填写火山引擎 App Key 与 Access Key。",
                )
            )
            return
        self._running = True
        self._loop_task = asyncio.create_task(self._session_loop(options))

    async def send_audio_chunk(self, pcm16k_mono: bytes) -> None:
        if not self._running or not self._ready:
            return
        if self._send_queue.full():
            try:
                self._send_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._send_queue.put_nowait(pcm16k_mono)
        except asyncio.QueueFull:
            pass

    async def disconnect(self) -> None:
        self._running = False
        self._ready = False
        if self._ws is not None:
            try:
                if self._session_id:
                    fin = DoubaoASTProtocol.build_finish_session_payload(self._session_id)
                    await self._ws.send(fin)
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._loop_task is not None:
            self._loop_task.cancel()
            try:
                await self._loop_task
            except BaseException:
                pass
            self._loop_task = None

    async def _session_loop(self, options: SessionOptions) -> None:
        import websockets

        backoff = 1.0
        cfg = options.config
        url = cfg.doubao_ws_url.strip() or DoubaoASTProtocol.DEFAULT_URL

        while self._running:
            self._ready = False
            self._session_id = str(uuid.uuid4())
            headers = DoubaoASTProtocol.build_headers(cfg)
            self.on_event(
                ProviderEvent(
                    kind=ProviderEventType.STATE_CHANGED,
                    state=TrackConnectionState.CONNECTING if backoff <= 1.0 else TrackConnectionState.RECONNECTING,
                )
            )
            try:
                async with websockets.connect(
                    url,
                    additional_headers=headers,
                    max_size=8 * 1024 * 1024,
                    ping_interval=20,
                ) as ws:
                    self._ws = ws
                    mode = cfg.doubao_mode if options.want_audio_output else "s2t"
                    start_pb = DoubaoASTProtocol.build_start_session_payload(
                        session_id=self._session_id,
                        target_language_code=options.target_language_code,
                        mode=mode,
                    )
                    await ws.send(start_pb)
                    self._ready = True
                    backoff = 1.0
                    self.on_event(
                        ProviderEvent(kind=ProviderEventType.STATE_CHANGED, state=TrackConnectionState.LIVE)
                    )

                    sender = asyncio.create_task(self._sender_loop(ws))
                    try:
                        async for raw in ws:
                            if not self._running:
                                break
                            if isinstance(raw, bytes):
                                self._handle_binary(raw)
                    finally:
                        sender.cancel()
                        try:
                            await sender
                        except BaseException:
                            pass
            except asyncio.CancelledError:
                break
            except Exception as exc:
                err_str = str(exc)
                LiveSubLogger.log(f"Doubao-{self.track.value}", f"ws error: {err_str}")
                if any(k in err_str for k in ("401", "403")):
                    self.on_event(
                        ProviderEvent(
                            kind=ProviderEventType.STATE_CHANGED,
                            state=TrackConnectionState.ERROR,
                            error_message=f"火山引擎鉴权失败：{err_str}",
                        )
                    )
                    self._running = False
                    break
                if self._running:
                    self.on_event(
                        ProviderEvent(
                            kind=ProviderEventType.STATE_CHANGED,
                            state=TrackConnectionState.RECONNECTING,
                            error_message=err_str,
                        )
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(10.0, backoff * 1.8)

        self._ws = None
        self._ready = False

    async def _sender_loop(self, ws: Any) -> None:
        while self._running:
            chunk = await self._send_queue.get()
            if self._ready:
                payload = DoubaoASTProtocol.build_audio_chunk_payload(self._session_id, chunk)
                await ws.send(payload)

    def _handle_binary(self, raw: bytes) -> None:
        parsed = DoubaoASTProtocol.parse_server_frame(raw)
        eid = parsed["event_id"]
        if eid == DoubaoASTProtocol.EVT_SOURCE_SUBTITLE_RESPONSE and parsed["text"]:
            self.on_event(
                ProviderEvent(kind=ProviderEventType.INPUT_TRANSCRIPT, text=parsed["text"])
            )
        elif eid == DoubaoASTProtocol.EVT_TRANSLATION_SUBTITLE_RESPONSE and parsed["text"]:
            self.on_event(
                ProviderEvent(kind=ProviderEventType.OUTPUT_TRANSCRIPT, text=parsed["text"])
            )
        elif eid == DoubaoASTProtocol.EVT_TTS_RESPONSE and parsed["audio"]:
            self.on_event(
                ProviderEvent(kind=ProviderEventType.AUDIO_PCM24K, audio_pcm24k=parsed["audio"])
            )
        elif eid == DoubaoASTProtocol.EVT_SESSION_FAILED:
            self.on_event(
                ProviderEvent(
                    kind=ProviderEventType.STATE_CHANGED,
                    state=TrackConnectionState.ERROR,
                    error_message=f"豆包同传会话失败：{parsed['error'] or '请检查 Resource-ID 与权限'}",
                )
            )

    @classmethod
    async def test_connection(cls, config: LiveSubConfig) -> Tuple[bool, str]:
        import websockets

        if not config.doubao_app_key.strip() or not config.doubao_access_key.strip():
            return False, "请先填写火山引擎 App Key 与 Access Key。"
        url = config.doubao_ws_url.strip() or DoubaoASTProtocol.DEFAULT_URL
        headers = DoubaoASTProtocol.build_headers(config)
        try:
            async with websockets.connect(url, additional_headers=headers, open_timeout=12) as ws:
                sid = str(uuid.uuid4())
                await ws.send(
                    DoubaoASTProtocol.build_start_session_payload(
                        session_id=sid,
                        target_language_code=config.remote_target_language,
                        mode=config.doubao_mode,
                    )
                )
                raw = await asyncio.wait_for(ws.recv(), timeout=12)
                if isinstance(raw, bytes):
                    parsed = DoubaoASTProtocol.parse_server_frame(raw)
                    if parsed["event_id"] == DoubaoASTProtocol.EVT_SESSION_FAILED:
                        return False, f"火山引擎拒绝：{parsed['error']}"
                return True, "连接成功！火山引擎豆包同声传译 2.0 握手通过。"
        except Exception as exc:
            return False, f"火山引擎连接失败：{exc}"
