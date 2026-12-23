"""Synthetic packet / frame builders shared by tests (no real captures)."""
from __future__ import annotations

import array
import base64
import json
import math
import socket
import struct
import zlib

SERVER_IP = "192.0.2.2"
CLIENT_IP = "192.0.2.3"
PORT = 8765
MASK = b"\x11\x22\x33\x44"
FIN, SYN, RST, ACK = 0x01, 0x02, 0x04, 0x10


def ws_frame(opcode: int, payload: bytes, masked: bool, fin: bool = True, force_len: int = 0,
             rsv1: bool = False) -> bytes:
    b0 = (0x80 if fin else 0) | (0x40 if rsv1 else 0) | opcode
    n = len(payload)
    mbit = 0x80 if masked else 0
    if n < 126 and force_len != 64:
        head = bytes([b0, mbit | n])
    elif n < 65536 and force_len != 64:
        head = bytes([b0, mbit | 126]) + struct.pack(">H", n)
    else:
        head = bytes([b0, mbit | 127]) + struct.pack(">Q", n)
    if masked:
        body = bytes(b ^ MASK[i % 4] for i, b in enumerate(payload))
        return head + MASK + body
    return head + payload


def audio_payload(seq: int, ts_ms: int, pcm: bytes, msg_type: int = 1) -> bytes:
    return struct.pack("<BBBBIQ", 0xA1, 0xB0, 1, msg_type, seq, ts_ms) + pcm


def relay_payload(seq: int, dev: str, room: str, pcm: bytes, flags: int = 1) -> bytes:
    body = bytes([flags, len(dev)]) + dev.encode() + bytes([len(room)]) + room.encode() + pcm
    return audio_payload(seq, 0, body[:0], 6) + body


def pcm_sine(amp: int, n: int = 1600, freq: float = 440.0, rate: int = 16000) -> bytes:
    a = array.array("h", (int(amp * math.sin(2 * math.pi * freq * i / rate)) for i in range(n)))
    return a.tobytes()


def wav_b64(rate: int, seconds: float, channels: int = 1, bits: int = 16) -> str:
    data_len = int(rate * seconds) * channels * bits // 8
    hdr = (b"RIFF" + struct.pack("<I", 36 + data_len) + b"WAVE" + b"fmt " +
           struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * channels * bits // 8,
                       channels * bits // 8, bits) + b"data" + struct.pack("<I", data_len))
    return base64.b64encode(hdr + bytes(data_len)).decode()


def text_json(obj: dict) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode()


def packet(src: str, dst: str, sport: int, dport: int, seq: int, flags: int, payload: bytes = b"") -> bytes:
    eth = b"\x00" * 12 + struct.pack(">H", 0x0800)
    tcp = struct.pack(">HHIIBBHHH", sport, dport, seq & 0xFFFFFFFF, 0, 5 << 4, flags, 65535, 0, 0)
    total = 20 + len(tcp) + len(payload)
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, total, 0, 0, 64, 6, 0,
                     socket.inet_aton(src), socket.inet_aton(dst))
    return eth + ip + tcp + payload


class Conn:
    """Builds both directions of one TCP connection with sequence tracking."""

    def __init__(self, cport: int = 40000, c_isn: int = 1000, s_isn: int = 9000) -> None:
        self.cport = cport
        self.c_seq, self.s_seq = c_isn + 1, s_isn + 1
        self.c_isn, self.s_isn = c_isn, s_isn

    def syn(self):
        return [packet(CLIENT_IP, SERVER_IP, self.cport, PORT, self.c_isn, SYN),
                packet(SERVER_IP, CLIENT_IP, PORT, self.cport, self.s_isn, SYN | ACK)]

    def up(self, data: bytes, mss: int = 1400, flags: int = ACK):
        out = []
        for i in range(0, len(data), mss):
            chunk = data[i:i + mss]
            out.append(packet(CLIENT_IP, SERVER_IP, self.cport, PORT, self.c_seq, flags, chunk))
            self.c_seq += len(chunk)
        return out

    def down(self, data: bytes, mss: int = 1400, flags: int = ACK):
        out = []
        for i in range(0, len(data), mss):
            chunk = data[i:i + mss]
            out.append(packet(SERVER_IP, CLIENT_IP, PORT, self.cport, self.s_seq, flags, chunk))
            self.s_seq += len(chunk)
        return out

    def fin(self):
        return [packet(CLIENT_IP, SERVER_IP, self.cport, PORT, self.c_seq, FIN | ACK)]


REQUEST = (b"GET /ws?secret=TOPSECRET HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
           b"Connection: Upgrade\r\nSec-WebSocket-Key: abc\r\n\r\n")
RESPONSE = b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"


def deflate_message(comp, data: bytes) -> bytes:
    """permessage-deflate: sync-flush and strip the 00 00 ff ff tail (RFC 7692)."""
    out = comp.compress(data) + comp.flush(zlib.Z_SYNC_FLUSH)
    assert out.endswith(b"\x00\x00\xff\xff")
    return out[:-4]


def new_comp(wbits: int = 15):
    return zlib.compressobj(wbits=-wbits)


def response_with(ext: str) -> bytes:
    return (b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Extensions: " + ext.encode() + b"\r\n\r\n")
