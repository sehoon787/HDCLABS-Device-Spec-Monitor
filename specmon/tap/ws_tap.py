"""수동 WebSocket 탭 — 박스 8765 포트의 단말↔ORC 트래픽을 AF_PACKET 으로 엿본다.

담당: 패킷 → TCP 재조립 → WS 프레임 파싱 → JSONL 이벤트, 중간 재동기(resync), 흐름별 메모리 상한,
  오디오 레벨 통계(순수 파이썬), 선택적 PCM 덤프(기본 꺼짐).
담당하지 않음: 분석·리포트(specmon.analyze / specmon.report), 패킷 송신·ORC 수정(수신 전용).

표준 라이브러리만 쓴다 — ORC 이미지 안에서 `python3 /tap/ws_tap.py` 로 단독 실행된다.
HTTP 요청줄·쿼리스트링·헤더·secret 은 기록하지 않는다. flow_open 에는 피어 ip:port 가 남는다(단말 IP 발견용).
"""
from __future__ import annotations

import argparse
import array
import base64
import binascii
import hashlib
import json
import math
import operator
import os
import re
import signal
import socket
import struct
import sys
import time
from typing import BinaryIO, Callable, NamedTuple, Optional

from wsdeflate import Inflater, parse_extensions  # sibling modules: same dir, stdlib only
from wsframes import AUDIO_MAGIC, FLOW_BUFFER_CAP, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG, WsMessage, WsParser, scan_sync

DEFAULT_PORT = 8765
ETH_P_ALL = 0x0003
ETH_HDR_LEN = 14
ETHERTYPE_IPV4 = 0x0800
ETHERTYPE_VLAN = 0x8100
IPPROTO_TCP = 6
TCP_FIN, TCP_SYN, TCP_RST, TCP_ACK = 0x01, 0x02, 0x04, 0x10

AUDIO_HEADER = struct.Struct("<BBBBIQ")  # magic0 magic1 version msg_type seq ts_ms
AUDIO_HEADER_LEN = AUDIO_HEADER.size  # 16
MSG_STREAM, MSG_RELAY = 1, 6  # 4 = utterance, 5 = enroll zip (recorded as plain audio)

OOO_MAX_SEGMENTS = 256  # out-of-order segments held per direction
OOO_MAX_BYTES = 1024 * 1024
HANDSHAKE_MAX_BYTES = 16 * 1024  # HTTP upgrade header size cap
FLOW_IDLE_S = 300.0
MAX_FLOWS = 2048
SUMMARY_INTERVAL_S = 60.0
FLUSH_INTERVAL_S = 1.0  # short: the live UI reads the stream
DBFS_FLOOR = -120.0
INT16_FULL_SCALE = 32768.0
WAV_PEEK_B64_CHARS = 88  # 66 decoded bytes, enough for RIFF + fmt + data chunk headers
WAV_DEFAULT_DATA_OFFSET = 44
SOCKET_TIMEOUT_S = 1.0
RCVBUF_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_MB = 256.0
SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]")


def parse_audio_header(payload: bytes) -> Optional[dict]:
    """Parse the 16-byte audio header; None when it is not an audio frame."""
    if len(payload) < AUDIO_HEADER_LEN:
        return None
    m0, m1, version, msg_type, seq, ts_ms = AUDIO_HEADER.unpack_from(payload)
    if (m0, m1) != AUDIO_MAGIC:
        return None
    return {"version": version, "msg_type": msg_type, "seq": seq, "dev_ts_ms": ts_ms}


def parse_relay(payload: bytes) -> Optional[dict]:
    """msg_type 6: header | flags | len+device_id | len+room_id | pcm."""
    hdr = parse_audio_header(payload)
    if hdr is None or hdr["msg_type"] != MSG_RELAY or len(payload) < AUDIO_HEADER_LEN + 2:
        return None
    flags, dlen = payload[AUDIO_HEADER_LEN], payload[AUDIO_HEADER_LEN + 1]
    pos = AUDIO_HEADER_LEN + 2 + dlen
    if len(payload) < pos + 1 or len(payload) < pos + 1 + payload[pos]:
        return None
    device_id = payload[AUDIO_HEADER_LEN + 2:pos].decode("utf-8", "replace")
    room_id = payload[pos + 1:pos + 1 + payload[pos]].decode("utf-8", "replace")
    pcm_offset = pos + 1 + payload[pos]
    return {**hdr, "flags": flags, "device_id": device_id, "room_id": room_id,
            "pcm_offset": pcm_offset, "payload_bytes": len(payload) - pcm_offset}


def _dbfs(amplitude: float) -> float:
    if amplitude <= 0:
        return DBFS_FLOOR
    return max(DBFS_FLOOR, 20.0 * math.log10(amplitude / INT16_FULL_SCALE))


def level_stats(pcm: bytes) -> Optional[dict]:
    """rms/peak in dBFS, clip count and DC offset (fraction of full scale)."""
    count = len(pcm) // 2
    if count == 0:
        return None
    samples = array.array("h")
    samples.frombytes(pcm[:count * 2])
    if sys.byteorder == "big":
        samples.byteswap()
    rms = math.sqrt(sum(map(operator.mul, samples, samples)) / count)
    peak = max(max(samples), -min(samples))
    clips = samples.count(32767) + samples.count(-32768)
    return {"rms_dbfs": round(_dbfs(rms), 2), "peak_dbfs": round(_dbfs(peak), 2),
            "clip_count": clips, "dc_offset": round(sum(samples) / count / INT16_FULL_SCALE, 6)}


def peek_wav(b64: str) -> Optional[dict]:
    """WAV fmt from the first bytes of a base64 string + data size from its length."""
    try:
        head = base64.b64decode(b64[:WAV_PEEK_B64_CHARS], validate=False)
    except (binascii.Error, ValueError):
        return None
    if len(head) < 36 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        return None
    fmt = None
    data_offset = None
    pos = 12
    while pos + 8 <= len(head):
        cid = head[pos:pos + 4]
        csize = struct.unpack_from("<I", head, pos + 4)[0]
        if cid == b"fmt " and pos + 8 + 16 <= len(head):
            _, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", head, pos + 8)
            fmt = (rate, channels, bits)
        if cid == b"data":
            data_offset = pos + 8
            break
        pos += 8 + csize + (csize & 1)
    if fmt is None:
        return None
    padding = len(b64) - len(b64.rstrip("="))
    total = len(b64) // 4 * 3 - min(padding, 2)
    offset = data_offset if data_offset is not None else WAV_DEFAULT_DATA_OFFSET
    data_bytes = max(0, total - offset)
    rate, channels, bits = fmt
    bytes_per_s = rate * channels * bits // 8
    duration_ms = round(data_bytes * 1000.0 / bytes_per_s, 1) if bytes_per_s else None
    return {"sample_rate": rate, "channels": channels, "bits": bits,
            "data_bytes": data_bytes, "duration_ms": duration_ms}


class Reassembler:
    """In-order byte stream from segments: drops retransmits, bounded out-of-order buffer."""

    def __init__(self, max_segments: int = OOO_MAX_SEGMENTS, max_bytes: int = OOO_MAX_BYTES) -> None:
        self.next_seq: Optional[int] = None
        self.ooo: dict[int, bytes] = {}
        self.ooo_bytes = 0
        self.dup_bytes = 0
        self.gap_skips = 0
        self.max_segments = max_segments
        self.max_bytes = max_bytes

    def _rel(self, seq: int) -> int:
        d = (seq - (self.next_seq or 0)) & 0xFFFFFFFF
        return d - (1 << 32) if d >= (1 << 31) else d

    def add(self, seq: int, data: bytes) -> tuple[bytes, bool]:
        """Return (new in-order bytes, gap_skipped)."""
        if not data:
            return b"", False
        if self.next_seq is None:
            self.next_seq = seq
        rel = self._rel(seq)
        if rel < 0:
            if -rel >= len(data):
                self.dup_bytes += len(data)
                return b"", False
            self.dup_bytes += -rel
            data = data[-rel:]
            rel = 0
            seq = self.next_seq
        if rel == 0:
            self.next_seq = (self.next_seq + len(data)) & 0xFFFFFFFF
            return b"".join([data, *self._drain()]), False
        old = self.ooo.get(seq)
        if old is None or len(old) < len(data):
            self.ooo_bytes += len(data) - (len(old) if old else 0)
            self.ooo[seq] = data
        if self.ooo_bytes > self.max_bytes or len(self.ooo) > self.max_segments:
            return self._skip_gap(), True
        return b"", False

    def _drain(self) -> list[bytes]:
        out: list[bytes] = []
        while self.ooo:
            key = min(self.ooo, key=self._rel)
            rel = self._rel(key)
            if rel > 0:
                break
            seg = self.ooo.pop(key)
            self.ooo_bytes -= len(seg)
            if -rel >= len(seg):
                self.dup_bytes += len(seg)
                continue
            seg = seg[-rel:]
            out.append(seg)
            self.next_seq = (self.next_seq + len(seg)) & 0xFFFFFFFF
        return out

    def _skip_gap(self) -> bytes:
        key = min(self.ooo, key=self._rel)
        self.next_seq = key
        self.gap_skips += 1
        return b"".join(self._drain())


class Segment(NamedTuple):
    src_ip: str
    dst_ip: str
    sport: int
    dport: int
    seq: int
    flags: int
    payload: bytes


def parse_packet(frame: bytes) -> Optional[Segment]:
    """Ethernet(+VLAN) / IPv4 / TCP (IPv6 is not supported) → Segment, else None."""
    if len(frame) < ETH_HDR_LEN:
        return None
    ethertype = struct.unpack_from(">H", frame, 12)[0]
    pos = ETH_HDR_LEN
    if ethertype == ETHERTYPE_VLAN and len(frame) >= pos + 4:
        ethertype = struct.unpack_from(">H", frame, pos + 2)[0]
        pos += 4
    if ethertype == ETHERTYPE_IPV4:
        if len(frame) < pos + 20:
            return None
        ihl = (frame[pos] & 0x0F) * 4
        total = struct.unpack_from(">H", frame, pos + 2)[0]
        frag = struct.unpack_from(">H", frame, pos + 6)[0] & 0x1FFF
        if frame[pos + 9] != IPPROTO_TCP or frag != 0:
            return None
        src, dst = socket.inet_ntoa(frame[pos + 12:pos + 16]), socket.inet_ntoa(frame[pos + 16:pos + 20])
        l4, l4_end = pos + ihl, min(len(frame), pos + total)
    else:
        return None
    if l4_end < l4 + 20:
        return None
    sport, dport, seq = struct.unpack_from(">HHI", frame, l4)
    doff = (frame[l4 + 12] >> 4) * 4
    flags = frame[l4 + 13]
    return Segment(src, dst, sport, dport, seq, flags, bytes(frame[l4 + doff:l4_end]))


def _zflag(msg: WsMessage) -> dict:
    """`deflate: true` when the frame on the wire was permessage-deflate compressed (wire_bytes is compressed)."""
    return {"deflate": True} if msg.compressed else {}


class DirState:
    def __init__(self, up: bool) -> None:
        self.up = up
        self.reasm = Reassembler()
        self.parser: Optional[WsParser] = None
        self.synced = False
        self.inflater: Optional[Inflater] = None
        self.pending = bytearray()  # scan buffer (resync) or handshake bytes


class Flow:
    def __init__(self, flow_id: str, state: str, now: float) -> None:
        self.id = flow_id
        self.state = state  # 'hs' (handshake) | 'midstream' | 'ws' | 'ignore'
        self.up = DirState(True)
        self.down = DirState(False)
        self.device_id: Optional[str] = None
        self.opened = False
        self.last_t = now
        self.msgs = {"up": 0, "down": 0}
        self.bytes = {"up": 0, "down": 0}
        self.up_pending_ws = bytearray()  # client bytes seen after the request, before the 101
        self.request_done = False
        self.peer = ""
        self.ext: Optional[dict] = None


class Tap:
    """Packets in, JSONL event dicts out (via `emit`)."""

    def __init__(self, port: int, emit: Callable[[dict], None], pcm_dir: Optional[str] = None) -> None:
        self.port = port
        self.emit = emit
        self.pcm_dir = pcm_dir
        self.flows: dict[tuple[str, int], Flow] = {}
        self.salt = os.urandom(8)
        self.opened_count = 0
        self.stats = dict.fromkeys(("packets", "events", "resync", "drops", "gap_skips", "flows",
                                    "undecodable_msgs"), 0)
        self._pcm_files: dict[str, BinaryIO] = {}
        self._now = 0.0

    def _event(self, kind: str, flow: Optional[Flow], **fields) -> None:
        ev = {"t": round(self._now, 6), "kind": kind}
        if flow is not None:
            ev["flow"] = flow.id
        ev.update(fields)
        self.stats["events"] += 1
        self.emit(ev)

    def _new_flow(self, key: tuple[str, int], state: str) -> Flow:
        if len(self.flows) >= MAX_FLOWS:
            oldest = min(self.flows, key=lambda k: self.flows[k].last_t)
            self._close(oldest, "evicted")
        self.opened_count += 1
        digest = hashlib.sha1(self.salt + f"{key[0]}|{key[1]}|{self.opened_count}".encode()).hexdigest()
        flow = Flow("f-" + digest[:8], state, self._now)
        flow.peer = "%s:%d" % key
        self.flows[key] = flow
        self.stats["flows"] += 1
        return flow

    def _close(self, key: tuple[str, int], cause: str) -> None:
        flow = self.flows.pop(key, None)
        if flow is None:
            return
        self.stats["gap_skips"] += flow.up.reasm.gap_skips + flow.down.reasm.gap_skips
        if flow.opened:
            self._event("flow_close", flow, cause=cause, dev=flow.device_id,
                        up_msgs=flow.msgs["up"], down_msgs=flow.msgs["down"],
                        up_bytes=flow.bytes["up"], down_bytes=flow.bytes["down"])

    def handle_frame(self, frame: bytes, ts: float) -> None:
        seg = parse_packet(frame)
        if seg is None:
            return
        self._now = ts
        if seg.dport == self.port:
            direction, key = "up", (seg.src_ip, seg.sport)
        elif seg.sport == self.port:
            direction, key = "down", (seg.dst_ip, seg.dport)
        else:
            return
        self.stats["packets"] += 1
        flow = self.flows.get(key)
        if direction == "up" and seg.flags & TCP_SYN and not seg.flags & TCP_ACK:
            self._close(key, "syn_reuse")
            flow = self._new_flow(key, "hs")
            flow.up.reasm.next_seq = (seg.seq + 1) & 0xFFFFFFFF
            return
        if direction == "down" and seg.flags & TCP_SYN and flow is not None:
            flow.down.reasm.next_seq = (seg.seq + 1) & 0xFFFFFFFF
            return
        if flow is None:
            if not seg.payload or seg.flags & (TCP_FIN | TCP_RST):
                return
            flow = self._new_flow(key, "midstream")
        flow.last_t = ts
        if seg.payload:
            self._on_segment(flow, direction, seg.seq, seg.payload)
        if seg.flags & (TCP_FIN | TCP_RST):
            self._close(key, "rst" if seg.flags & TCP_RST else "fin")

    def tick(self, now: float) -> None:
        """Evict idle flows."""
        self._now = now
        for key in [k for k, f in self.flows.items() if now - f.last_t > FLOW_IDLE_S]:
            self._close(key, "idle")

    def close(self) -> None:
        for key in list(self.flows):
            self._close(key, "tap_stop")
        for handle in self._pcm_files.values():
            handle.close()
        self._pcm_files.clear()

    # -- per-direction stream handling
    def _on_segment(self, flow: Flow, direction: str, seq: int, data: bytes) -> None:
        ds = flow.up if direction == "up" else flow.down
        chunk, gap = ds.reasm.add(seq, data)
        if gap and flow.state in ("ws", "midstream"):
            if ds.parser is not None:
                ds.parser.take_buffer()
            ds.parser, ds.synced = None, False
            ds.pending.clear()
            self._event("resync", flow, dir=direction, cause="tcp_gap", skipped_bytes=0)
            self.stats["resync"] += 1
        if not chunk or flow.state == "ignore":
            return
        if flow.state == "hs":
            self._handshake(flow, direction, chunk)
        else:
            self._consume_ws(flow, direction, ds, chunk)

    def _handshake(self, flow: Flow, direction: str, chunk: bytes) -> None:
        ds = flow.up if direction == "up" else flow.down
        if flow.request_done and direction == "up":
            flow.up_pending_ws += chunk  # request fully seen; waiting for the 101
            if len(flow.up_pending_ws) > HANDSHAKE_MAX_BYTES:
                flow.state = "ignore"
            return
        ds.pending += chunk
        end = bytes(ds.pending).find(b"\r\n\r\n")
        if end < 0:
            if len(ds.pending) > HANDSHAKE_MAX_BYTES:
                flow.state = "ignore"
            return
        head, rest = bytes(ds.pending[:end]), bytes(ds.pending[end + 4:])
        ds.pending.clear()
        if direction == "up":
            if not head.startswith(b"GET "):
                flow.state = "ignore"
                return
            flow.request_done = True
            flow.up_pending_ws += rest
            return
        if not head.startswith(b"HTTP/1.1 101"):
            flow.state = "ignore"  # plain HTTP — nothing recorded
            return
        flow.state = "ws"
        flow.opened = True
        flow.up.parser, flow.up.synced = WsParser(True), True
        flow.down.parser, flow.down.synced = WsParser(False), True
        flow.ext = parse_extensions(head)  # only the Sec-WebSocket-Extensions header is read
        if flow.ext:
            ext = flow.ext
            flow.up.inflater = Inflater(ext["client_max_window_bits"], ext["client_no_context_takeover"])
            flow.down.inflater = Inflater(ext["server_max_window_bits"], ext["server_no_context_takeover"])
        self._event("flow_open", flow, upgrade=True, midstream=False, peer=flow.peer, ext=flow.ext)
        early = bytes(flow.up_pending_ws)
        flow.up_pending_ws.clear()
        if early:
            self._consume_ws(flow, "up", flow.up, early)
        if rest:
            self._consume_ws(flow, "down", flow.down, rest)

    def _consume_ws(self, flow: Flow, direction: str, ds: DirState, chunk: bytes) -> None:
        if ds.synced:
            left = self._feed(flow, direction, ds, chunk)
            if left is None:
                return
            ds.pending = bytearray(left)
        else:
            ds.pending += chunk
        while True:
            data = self._scan(flow, direction, ds)
            if data is None:
                break
            left = self._feed(flow, direction, ds, data)
            if left is None:
                break
            ds.pending = bytearray(left)
        if len(ds.pending) > FLOW_BUFFER_CAP:
            ds.pending.clear()
            self.stats["drops"] += 1
            self._event("drop", flow, dir=direction, cause="buffer_cap")

    def _scan(self, flow: Flow, direction: str, ds: DirState) -> Optional[bytes]:
        kind, idx = scan_sync(ds.pending, direction == "up")
        if kind == "none":
            ds.pending.clear()
            return None
        if kind == "need":
            del ds.pending[:idx]
            return None
        data = bytes(ds.pending[idx:])
        ds.pending.clear()
        ds.parser, ds.synced = WsParser(direction == "up"), True
        self.stats["resync"] += 1
        self._event("resync", flow, dir=direction, cause="midstream", skipped_bytes=idx)
        if not flow.opened:
            flow.opened, flow.state = True, "ws"
            self._event("flow_open", flow, upgrade=False, midstream=True, peer=flow.peer)
        return data

    def _feed(self, flow: Flow, direction: str, ds: DirState, data: bytes) -> Optional[bytes]:
        """Parse; on a protocol error return the unparsed rest (minus one byte) for rescanning."""
        parser = ds.parser
        assert parser is not None
        for msg in parser.feed(data):
            self._on_message(flow, direction, msg)
        if not parser.error:
            return None
        self._event("resync", flow, dir=direction, cause=parser.error, skipped_bytes=0)
        self.stats["resync"] += 1
        rest = parser.take_buffer()
        ds.parser, ds.synced = None, False
        return rest[1:]

    # -- message → event
    def _on_message(self, flow: Flow, direction: str, msg: WsMessage) -> None:
        flow.msgs[direction] += 1
        flow.bytes[direction] += msg.wire_bytes
        if msg.opcode in (OP_CLOSE, OP_PING, OP_PONG):
            name = {OP_CLOSE: "close", OP_PING: "ping", OP_PONG: "pong"}[msg.opcode]
            self._event("ctrl", flow, dir=direction, op=name, wire_bytes=msg.wire_bytes)
            return
        if msg.compressed:
            inflater = (flow.up if direction == "up" else flow.down).inflater
            data = inflater.inflate(msg.payload) if inflater else None
            if data is None:  # no context (tap joined mid-stream) or corrupt: keep timing and size only
                self.stats["undecodable_msgs"] += 1
                self._event("frame", flow, dir=direction, decoded=False, wire_bytes=msg.wire_bytes,
                            opcode="binary" if msg.opcode == OP_BINARY else "text")
                return
            msg = msg._replace(payload=data)
        if msg.opcode == OP_BINARY:
            self._binary(flow, direction, msg)
        else:
            self._text(flow, direction, msg)

    def _binary(self, flow: Flow, direction: str, msg: WsMessage) -> None:
        hdr = parse_audio_header(msg.payload)
        if hdr is None:
            self._event("binary", flow, dir=direction, wire_bytes=msg.wire_bytes,
                        payload_bytes=len(msg.payload), **_zflag(msg))
            return
        relay = parse_relay(msg.payload) if direction == "down" else None
        if relay is not None:
            self._event("relay", flow, dir=direction, msg_type=relay["msg_type"], seq=relay["seq"],
                        device_id=relay["device_id"], room_id=relay["room_id"],
                        payload_bytes=relay["payload_bytes"], wire_bytes=msg.wire_bytes, **_zflag(msg))
            return
        pcm = msg.payload[AUDIO_HEADER_LEN:]
        fields = {"dir": direction, "msg_type": hdr["msg_type"], "seq": hdr["seq"],
                  "dev_ts_ms": hdr["dev_ts_ms"], "payload_bytes": len(pcm),
                  "wire_bytes": msg.wire_bytes, "dev": flow.device_id, **_zflag(msg)}
        stats = level_stats(pcm)
        if stats:
            fields.update(stats)
        self._event("audio", flow, **fields)
        if self.pcm_dir and direction == "up" and hdr["msg_type"] == MSG_STREAM:
            self._pcm_write(flow, pcm)

    def _text(self, flow: Flow, direction: str, msg: WsMessage) -> None:
        try:
            obj = json.loads(msg.payload)
        except (ValueError, UnicodeDecodeError):
            obj = None
        mtype = obj.get("type") if isinstance(obj, dict) else None
        fields = {"dir": direction, "type": mtype if isinstance(mtype, str) else "?",
                  "wire_bytes": msg.wire_bytes, "payload_bytes": len(msg.payload), "dev": flow.device_id,
                  **_zflag(msg)}
        if isinstance(obj, dict):
            if mtype == "register":
                flow.device_id = obj.get("device_id") if isinstance(obj.get("device_id"), str) else None
                fields["dev"] = flow.device_id
                for key in ("device_id", "room_id", "device_type", "firmware_version"):
                    fields[key] = obj.get(key)
                fields["capabilities"] = obj.get("capabilities")
            elif mtype == "play_tts":
                fields["text"] = obj.get("text")
                b64 = obj.get("audio_b64")
                if isinstance(b64, str):
                    fields["audio_b64_len"] = len(b64)
                    fields["wav"] = peek_wav(b64)
            elif mtype == "mute":
                fields["duration_ms"] = obj.get("duration_ms")
        self._event("text", flow, **fields)

    def _pcm_write(self, flow: Flow, pcm: bytes) -> None:
        name = SAFE_NAME.sub("_", flow.device_id or flow.id)
        handle = self._pcm_files.get(name)
        if handle is None:
            handle = open(os.path.join(self.pcm_dir or ".", name + ".s16le"), "ab")
            self._pcm_files[name] = handle
        handle.write(pcm)


class EventWriter:
    """JSONL file writer with a size limit."""

    def __init__(self, path: str, max_bytes: int) -> None:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        self.fh = os.fdopen(fd, "w", encoding="utf-8")
        self.max_bytes = max_bytes
        self.written = 0
        self._last_flush = time.monotonic()

    def write(self, ev: dict) -> None:
        line = json.dumps(ev, ensure_ascii=False, separators=(",", ":")) + "\n"
        self.fh.write(line)
        self.written += len(line.encode("utf-8"))

    def maybe_flush(self) -> None:
        if time.monotonic() - self._last_flush >= FLUSH_INTERVAL_S:
            self.fh.flush()
            self._last_flush = time.monotonic()

    @property
    def over_limit(self) -> bool:
        return self.max_bytes > 0 and self.written >= self.max_bytes

    def close(self) -> None:
        self.fh.flush()
        self.fh.close()


def _summary_line(tap: Tap, writer: EventWriter, started: float) -> str:
    s = tap.stats
    return "[ws_tap] t=%ds active=%d out_kb=%d %s" % (
        time.time() - started, len(tap.flows), writer.written // 1024,
        " ".join("%s=%d" % kv for kv in s.items()))


def run(port: int, out: str, duration_s: float, max_mb: float, pcm_dir: Optional[str]) -> int:
    if not hasattr(socket, "AF_PACKET"):
        print("[ws_tap] AF_PACKET is Linux-only", file=sys.stderr)
        return 2
    if pcm_dir:
        os.makedirs(pcm_dir, mode=0o700, exist_ok=True)
        print("[ws_tap] WARNING: --pcm-dir is ON, raw microphone audio will be stored in %s" % pcm_dir,
              file=sys.stderr)
    writer = EventWriter(out, int(max_mb * 1024 * 1024))
    tap = Tap(port, writer.write, pcm_dir)
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.ntohs(ETH_P_ALL))
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RCVBUF_BYTES)
    sock.settimeout(SOCKET_TIMEOUT_S)
    stop = {"flag": False}
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.update(flag=True))
    started = time.time()
    writer.write({"t": round(started, 6), "kind": "meta", "event": "tap_start", "port": port,
                  "duration_s": duration_s, "pcm_dump": bool(pcm_dir)})
    next_summary = started + SUMMARY_INTERVAL_S
    while not stop["flag"] and time.time() - started < duration_s and not writer.over_limit:
        try:
            frame, _addr = sock.recvfrom(65535)
        except socket.timeout:
            frame = None
        now = time.time()
        if frame is not None:
            tap.handle_frame(frame, now)
        writer.maybe_flush()
        if now >= next_summary:
            tap.tick(now)
            print(_summary_line(tap, writer, started), file=sys.stderr)
            next_summary = now + SUMMARY_INTERVAL_S
    tap.close()
    reason = "signal" if stop["flag"] else "size" if writer.over_limit else "duration"
    writer.write({"t": round(time.time(), 6), "kind": "meta", "event": "tap_stop", "reason": reason,
                  "stats": tap.stats})
    writer.close()
    sock.close()
    print(_summary_line(tap, writer, started) + " stop=" + reason, file=sys.stderr)
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Passive WS tap for the ORC device port")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--out", required=True)
    ap.add_argument("--duration-s", type=float, required=True, help="hard stop")
    ap.add_argument("--max-mb", type=float, default=DEFAULT_MAX_MB, help="stop when output exceeds")
    ap.add_argument("--pcm-dir", default=None, help="OPTIONAL raw PCM dump (privacy: off by default)")
    args = ap.parse_args(argv)
    return run(args.port, args.out, args.duration_s, args.max_mb, args.pcm_dir)


if __name__ == "__main__":
    sys.exit(main())
