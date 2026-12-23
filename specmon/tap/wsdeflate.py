"""permessage-deflate 지원 (표준 라이브러리 전용, ws_tap.py 의 동생 모듈).

담당: 101 응답에서 `Sec-WebSocket-Extensions` 헤더 한 줄만 뽑아 파라미터 해석, 방향별 zlib 해제기(컨텍스트
  유지/비유지), 해제 크기 상한(zip bomb 방지).
담당하지 않음: 프레임 파싱(wsframes.py), 이벤트 생성(ws_tap.py). 다른 헤더·요청줄은 읽지도 기록하지도 않는다.
"""
from __future__ import annotations

import re
import zlib
from typing import Optional

DEFLATE_TAIL = b"\x00\x00\xff\xff"  # stripped by the sender (RFC 7692), re-appended before inflating
MAX_INFLATED_BYTES = 8 * 1024 * 1024
DEFAULT_WINDOW_BITS = 15
MIN_INFLATE_BITS = 9  # zlib raw inflate cannot use 8; a 9-bit window decodes 8-bit streams too
EXT_HEADER_RE = re.compile(rb"^sec-websocket-extensions:[ \t]*(.*?)[ \t]*$", re.I | re.M)


def parse_extensions(head: bytes) -> Optional[dict]:
    """Negotiated permessage-deflate parameters from a 101 response head, or None."""
    m = EXT_HEADER_RE.search(head.replace(b"\r", b""))
    if m is None:
        return None
    value = m.group(1).decode("ascii", "replace")
    for offer in value.split(","):
        parts = [p.strip() for p in offer.split(";")]
        if parts[0].lower() != "permessage-deflate":
            continue
        params = {}
        for part in parts[1:]:
            key, _, val = part.partition("=")
            params[key.strip().lower()] = val.strip().strip('"')
        return {"deflate": True,
                "client_no_context_takeover": "client_no_context_takeover" in params,
                "server_no_context_takeover": "server_no_context_takeover" in params,
                "client_max_window_bits": _bits(params.get("client_max_window_bits")),
                "server_max_window_bits": _bits(params.get("server_max_window_bits"))}
    return None


def _bits(value: Optional[str]) -> int:
    try:
        return min(15, max(8, int(value))) if value else DEFAULT_WINDOW_BITS
    except ValueError:
        return DEFAULT_WINDOW_BITS


class Inflater:
    """One per direction. Keeps the LZ77 window across messages unless no_context_takeover was negotiated."""

    def __init__(self, window_bits: int, no_context_takeover: bool) -> None:
        self.wbits = max(window_bits, MIN_INFLATE_BITS)
        self.no_takeover = no_context_takeover
        self.broken = False
        self._obj = zlib.decompressobj(-self.wbits)

    def inflate(self, payload: bytes) -> Optional[bytes]:
        """Decompressed message, or None on error/oversize (context takeover then stays broken)."""
        if self.broken:
            return None
        obj = zlib.decompressobj(-self.wbits) if self.no_takeover else self._obj
        try:
            out = obj.decompress(payload + DEFLATE_TAIL, MAX_INFLATED_BYTES)
            if obj.unconsumed_tail:
                raise zlib.error("inflated size over cap")
        except zlib.error:
            self.broken = not self.no_takeover
            return None
        return out
