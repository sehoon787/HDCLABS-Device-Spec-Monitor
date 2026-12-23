"""WebSocket 프레임 파서와 중간 재동기 스캐너 (표준 라이브러리 전용, ws_tap.py 의 동생 모듈).

담당: RFC 6455 프레임 파싱(마스크·16/64비트 길이·조각 메시지·RSV1=permessage-deflate 표시),
  이미 열린 연결의 프레임 경계 탐색(비압축은 매직/`{"type"`, 압축은 후속 헤더 연쇄 검증).
담당하지 않음: 압축 해제(wsdeflate.py), TCP 재조립·이벤트(ws_tap.py).
"""
from __future__ import annotations

import re
import struct
from typing import NamedTuple, Optional

FLOW_BUFFER_CAP = 4 * 1024 * 1024  # largest accepted frame / scan buffer
AUDIO_MAGIC = (0xA1, 0xB0)
DOWN_TEXT_SYNC = b'{"type"'
RESYNC_VERIFY_MAX = 64 * 1024  # uncompressed frames bigger than this are accepted without next-frame check
KNOWN_FIRST_BYTES = (0x81, 0x82, 0x88, 0x89, 0x8A)  # FIN + text/binary/close/ping/pong
CHAIN_FIRST_BYTES = (0x81, 0x82, 0xC1, 0xC2, 0x88, 0x89, 0x8A)  # same, plus RSV1 (compressed) data frames
CHAIN_DEPTH = 2  # compressed candidates must be followed by this many parseable frame headers
UP_MARKERS = re.compile(b"[\x82\xc2]")  # FIN + binary (+ RSV1)
DOWN_MARKERS = re.compile(b"[\x81\x82\xc1\xc2]")
OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA
RSV1 = 0x40
RSV23 = 0x30


class WsMessage(NamedTuple):
    opcode: int
    payload: bytes  # still compressed when `compressed` is True
    wire_bytes: int
    compressed: bool = False


def unmask(payload: bytes, mask: bytes) -> bytes:
    n = len(payload)
    if n == 0:
        return payload
    key = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(payload, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")


def frame_header(buf, off: int):
    """(header_len, payload_len, masked, mask) or None when incomplete."""
    if len(buf) - off < 2:
        return None
    b1 = buf[off + 1]
    masked = bool(b1 & 0x80)
    ln = b1 & 0x7F
    ext = 2 if ln == 126 else 8 if ln == 127 else 0
    hlen = 2 + ext + (4 if masked else 0)
    if len(buf) - off < hlen:
        return None
    if ln == 126:
        ln = struct.unpack_from(">H", buf, off + 2)[0]
    elif ln == 127:
        ln = struct.unpack_from(">Q", buf, off + 2)[0]
    mask = bytes(buf[off + 2 + ext:off + 2 + ext + 4]) if masked else b""
    return hlen, ln, masked, mask


class WsParser:
    """Incremental frame parser. Never raises: sets `.error` and stops on bad input."""

    def __init__(self, expect_masked: bool, max_frame: int = FLOW_BUFFER_CAP) -> None:
        self.expect_masked = expect_masked
        self.max_frame = max_frame
        self.buf = bytearray()
        self.error: Optional[str] = None
        self._frag_op: Optional[int] = None
        self._frag_comp = False
        self._frag_parts: list[bytes] = []
        self._frag_wire = 0

    def take_buffer(self) -> bytes:
        data = bytes(self.buf)
        self.buf.clear()
        return data

    def feed(self, data: bytes) -> list[WsMessage]:
        out: list[WsMessage] = []
        if self.error:
            return out
        self.buf += data
        while True:
            hdr = frame_header(self.buf, 0)
            if hdr is None:
                break
            hlen, plen, masked, mask = hdr
            b0 = self.buf[0]
            opcode, fin = b0 & 0x0F, bool(b0 & 0x80)
            err = self._check(b0, opcode, fin, masked, plen)
            if err:
                self.error = err
                break
            if len(self.buf) < hlen + plen:
                break
            payload = bytes(self.buf[hlen:hlen + plen])
            del self.buf[:hlen + plen]
            msg = self._assemble(opcode, fin, unmask(payload, mask) if masked else payload,
                                 hlen + plen, bool(b0 & RSV1))
            if msg is not None:
                out.append(msg)
            if self.error:
                break
        return out

    def _check(self, b0: int, opcode: int, fin: bool, masked: bool, plen: int) -> Optional[str]:
        if b0 & RSV23:
            return "rsv_bits"
        if b0 & RSV1 and (opcode == OP_CONT or opcode >= OP_CLOSE):
            return "bad_rsv1"  # RSV1 only marks the first frame of a data message
        if masked != self.expect_masked:
            return "mask_mismatch"
        if opcode not in (OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG):
            return "bad_opcode"
        if opcode >= OP_CLOSE and (not fin or plen > 125):
            return "bad_control"
        if plen > self.max_frame:
            return "frame_too_large"
        return None

    def _assemble(self, opcode: int, fin: bool, payload: bytes, wire: int, rsv1: bool) -> Optional[WsMessage]:
        if opcode >= OP_CLOSE:
            return WsMessage(opcode, payload, wire)
        if opcode == OP_CONT:
            if self._frag_op is None:
                self.error = "orphan_continuation"
                return None
        elif self._frag_op is not None:
            self.error = "interleaved_data_frame"
            return None
        else:
            self._frag_op, self._frag_comp = opcode, rsv1
        self._frag_parts.append(payload)
        self._frag_wire += wire
        if sum(map(len, self._frag_parts)) > self.max_frame:
            self.error = "message_too_large"
            return None
        if not fin:
            return None
        msg = WsMessage(self._frag_op or opcode, b"".join(self._frag_parts), self._frag_wire, self._frag_comp)
        self._frag_op, self._frag_comp, self._frag_parts, self._frag_wire = None, False, [], 0
        return msg


def _check_chain(buf, j: int, hlen: int, plen: int, up: bool) -> str:
    """Compressed frame: valid when the next CHAIN_DEPTH frame headers parse at exact offsets."""
    if plen > FLOW_BUFFER_CAP:
        return "no"
    pos, verified = j + hlen + plen, 0
    while verified < CHAIN_DEPTH:
        if len(buf) == pos and verified >= 1:
            return "ok"  # buffer ends on a frame boundary after one verified successor
        if len(buf) <= pos:
            return "need"
        if buf[pos] not in CHAIN_FIRST_BYTES:
            return "no"
        nxt = frame_header(buf, pos)
        if nxt is None:
            return "need"
        nh, nplen, nmasked, _ = nxt
        if nmasked != up or nplen > FLOW_BUFFER_CAP:
            return "no"
        pos += nh + nplen
        verified += 1
    return "ok"


def _check_candidate(buf, j: int, up: bool) -> str:
    """'ok' | 'need' | 'no' for a possible frame start at buf[j]."""
    hdr = frame_header(buf, j)
    if hdr is None:
        return "need"
    hlen, plen, masked, mask = hdr
    if masked != up:
        return "no"
    if buf[j] & RSV1:
        return _check_chain(buf, j, hlen, plen, up)
    if buf[j] != (0x82 if up else 0x81):
        return "no"
    peek = 2 if up else len(DOWN_TEXT_SYNC)  # up -> A1 B0 after unmasking, down -> {"type"
    if (up and (buf[j + 1] & 0x7F) < 126) or plen < peek:
        return "no"
    if len(buf) < j + hlen + peek:
        return "need"
    first = bytes(buf[j + hlen:j + hlen + peek])
    if up:
        first = unmask(first, mask)
        if (first[0], first[1]) != AUDIO_MAGIC:
            return "no"
    elif first != DOWN_TEXT_SYNC:
        return "no"
    end = j + hlen + plen
    if plen > RESYNC_VERIFY_MAX:
        return "ok"
    if len(buf) < end:
        return "need"
    if len(buf) == end:
        return "ok"  # nothing after it yet; accept rather than stall on sparse traffic
    return "ok" if buf[end] in KNOWN_FIRST_BYTES else "no"


def scan_sync(buf, up: bool) -> tuple[str, int]:
    """Find a frame boundary in a mid-stream buffer: ('found'|'need', idx) or ('none', 0)."""
    markers = UP_MARKERS if up else DOWN_MARKERS
    start = 0
    while True:
        m = markers.search(buf, start)
        if m is None:
            return "none", 0
        res = _check_candidate(buf, m.start(), up)
        if res == "ok":
            return "found", m.start()
        if res == "need":
            return "need", m.start()
        start = m.start() + 1
