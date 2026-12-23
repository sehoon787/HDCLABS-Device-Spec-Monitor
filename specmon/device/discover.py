"""단말 IP 발견 — 박스의 ORC 컨테이너 /proc/net/tcp 에서 8765 연결 피어를 읽는다.

담당: /proc/net/tcp 파싱, 박스 ssh 로 읽기, tap register(flow_open 의 peer)·/v1/ops/devices 로 IP 라벨링.
담당하지 않음: 활성화·터널·샘플링.
"""
from __future__ import annotations

import json
import shlex
import socket
import struct
from dataclasses import dataclass
from typing import Mapping, Optional

from specmon import constants as C
from specmon.config.sites import Site
from specmon.device.identity import Ident, ManualEntry
from specmon.device.learned import LearnedEntry
from specmon.device.orc_registry import OrcIdent
from specmon.device.sshrun import SshError, SshRunner

TCP_ESTABLISHED = "01"
READ_TCP_PY = "print(open('/proc/net/tcp').read())"


@dataclass(frozen=True)
class Peer:
    ip: str
    port: int


@dataclass(frozen=True)
class LabeledPeer:
    ip: str
    dev: Optional[str]
    room: Optional[str]
    device_type: Optional[str]
    source: str  # "manual" | "tap" (register) | "orc_db" | "tts_burst" | "correlation" | "ops" | "none"


def _hex_addr(token: str) -> tuple[str, int]:
    host, port = token.split(":")
    return socket.inet_ntoa(struct.pack("<I", int(host, 16))), int(port, 16)


def parse_proc_net_tcp(text: str, local_port: int) -> list[Peer]:
    peers = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 4 or parts[3] != TCP_ESTABLISHED:
            continue
        try:
            (_, lport), (rip, rport) = _hex_addr(parts[1]), _hex_addr(parts[2])
        except (ValueError, struct.error):
            continue
        if lport == local_port:
            peers.append(Peer(rip, rport))
    return peers


def read_peers(runner: SshRunner, site: Site) -> list[Peer]:
    cmd = "docker exec %s python3 -c %s" % (shlex.quote(site.container), shlex.quote(READ_TCP_PY))
    return parse_proc_net_tcp(runner.check(cmd).decode("utf-8", "replace"), site.orc_port)


def read_ops_devices(runner: SshRunner, site: Site) -> list[dict]:
    out = runner.check("curl -s -m 5 localhost:%d/v1/ops/devices" % site.orc_port)
    try:
        data = json.loads(out)
    except ValueError as exc:
        raise SshError("ops/devices returned non-JSON") from exc
    return data if isinstance(data, list) else []


def label_peers(peers: list[Peer], tap_events: list[dict], ops_devices: list[dict],
                correlated: Optional[Mapping[str, Ident]] = None,
                manual: Optional[Mapping[str, ManualEntry]] = None,
                burst: Optional[Mapping[str, Ident]] = None,
                learned: Optional[Mapping[str, LearnedEntry]] = None,
                orc_db: Optional[Mapping[str, OrcIdent]] = None) -> list[LabeledPeer]:
    """ip -> device. Precedence: manual > tap register (flow_open.peer + register on the same flow) > ORC device DB
    (`orc_db`, the ip ORC recorded at register) > stored register
    (`learned`, survives restarts) > TTS burst (down frame vs ORC `[tts]` time) > hub log correlation > other stored
    mappings > a single unambiguous leftover ops device. ops/devices adds room/type."""
    correlated, manual, burst, learned = correlated or {}, manual or {}, burst or {}, learned or {}
    orc_db = orc_db or {}
    peers = list({p.ip: p for p in peers}.values())  # one device holds several TCP connections: dedupe by ip
    flow_ip = {e["flow"]: e["peer"].rsplit(":", 1)[0] for e in tap_events
               if e.get("kind") == "flow_open" and e.get("peer")}
    by_ip = {}
    for e in tap_events:
        if e.get("kind") == "text" and e.get("type") == "register" and e.get("flow") in flow_ip:
            by_ip[flow_ip[e["flow"]]] = e
    ops = {d.get("device_id"): d for d in ops_devices}
    out = []
    for peer in peers:
        reg = by_ip.get(peer.ip)
        if peer.ip in manual:
            m = manual[peer.ip]
            info = ops.get(m.device_id, {}) if m.device_id else {}
            out.append(LabeledPeer(peer.ip, m.device_id, info.get("room_id"), m.device_type, "manual"))
            continue
        stored = learned.get(peer.ip)
        if reg is None and peer.ip in orc_db:
            o = orc_db[peer.ip]
            info = ops.get(o.dev, {})
            out.append(LabeledPeer(peer.ip, o.dev, o.room or info.get("room_id"),
                                   o.device_type or info.get("device_type"), "orc_db"))
            continue
        if reg is None and stored and stored.source == "register":
            info = ops.get(stored.dev, {})
            out.append(LabeledPeer(peer.ip, stored.dev, stored.room or info.get("room_id"),
                                   stored.device_type or info.get("device_type"), "tap"))
            continue
        if reg is None and peer.ip in burst:
            b = burst[peer.ip]
            info = ops.get(b.dev, {})
            out.append(LabeledPeer(peer.ip, b.dev, b.room or info.get("room_id"),
                                   b.device_type or info.get("device_type"), "tts_burst"))
            continue
        if reg is None and peer.ip in correlated:
            c = correlated[peer.ip]
            info = ops.get(c.dev, {})
            out.append(LabeledPeer(peer.ip, c.dev, c.room or info.get("room_id"),
                                   c.device_type or info.get("device_type"), "correlation"))
            continue
        if reg is None and stored:
            info = ops.get(stored.dev, {})
            out.append(LabeledPeer(peer.ip, stored.dev, stored.room or info.get("room_id"),
                                   stored.device_type or info.get("device_type"), stored.source))
            continue
        if reg is None:
            out.append(LabeledPeer(peer.ip, None, None, None, "none"))
            continue
        info = ops.get(reg.get("device_id"), {})
        out.append(LabeledPeer(peer.ip, reg.get("device_id"), reg.get("room_id") or info.get("room_id"),
                               reg.get("device_type") or info.get("device_type"), "tap"))
    leftover_peers = [i for i, p in enumerate(out) if p.source == "none"]
    used = {p.dev for p in out if p.dev}
    leftover_ops = [d for d in ops_devices if d.get("device_id") and d["device_id"] not in used]
    if len(leftover_peers) == len(leftover_ops) == 1:  # one unknown peer and one unknown device: unambiguous
        d, i = leftover_ops[0], leftover_peers[0]
        out[i] = LabeledPeer(out[i].ip, d.get("device_id"), d.get("room_id"), d.get("device_type"), "ops")
    return out


def short_id(dev: str, limit: int = 12) -> str:
    return dev if len(dev) <= limit else dev[:5] + "…" + dev[-4:]


def device_tag(room: Optional[str], device_type: Optional[str]) -> str:
    """`회의실 스피커`: Korean room + type labels, unknown keys as-is, missing parts skipped."""
    parts = [C.ROOM_LABELS.get(room, room) if room else None, C.TYPE_LABELS.get(device_type, device_type)
             if device_type else None]
    return " ".join(x for x in parts if x)


def device_labels(peers: list[LabeledPeer]) -> list[str]:
    """`ip  [회의실 스피커]` (identified: room + type; manual role only: type; unidentified: `미식별`). Unique."""
    labels: list[str] = []
    for p in peers:
        tag = device_tag(p.room, p.device_type) or (short_id(p.dev) if p.dev else "미식별")
        label = "%s  [%s]" % (p.ip, tag)
        n, base = 1, label
        while label in labels:
            n += 1
            label = "%s #%d" % (base, n)
        labels.append(label)
    return labels


def device_tip(dev: Optional[str], source: Optional[str]) -> str:
    """Tooltip: the full device id and where the identification came from."""
    return "device_id: %s · 출처: %s" % (dev or "-", source or "none")
