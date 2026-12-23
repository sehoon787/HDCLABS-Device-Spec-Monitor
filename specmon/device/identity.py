"""기기 정체성 병합 재료 — 탭 register·ORC 로그 상관·수동 지정.

담당: 탭 flow_open/flow_close/register 와 ORC registered/ws_closed 이벤트를 모아 ip→기기 상관(±창)을 계산,
  TTS 다운링크 버스트(큰 down 프레임)와 ORC `[tts] dev=` 시각 상관(재접속 없이 식별),
  수동 지정(sites.toml + out/<site>/identity.json) 읽기·쓰기·검증.
담당하지 않음: 우선순위 병합(discover.label_peers), 원격 디버그 대상 결정(collector).
"""
from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict, deque
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from specmon import constants as C

IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
DEVICE_ID_RE = re.compile(r"^[\w.\-]{1,64}$")
MAX_FLOWS_KEPT = 2_000


@dataclass(frozen=True)
class Ident:
    dev: str
    room: Optional[str]
    device_type: Optional[str]


@dataclass(frozen=True)
class ManualEntry:
    role: str  # key of C.ROLE_TYPES
    device_id: Optional[str] = None

    @property
    def device_type(self) -> str:
        return C.ROLE_TYPES[self.role]


def parse_entry(raw: object) -> Optional[ManualEntry]:
    """Validates one `{role, device_id?}`; anything malformed is rejected (None)."""
    if not isinstance(raw, dict) or raw.get("role") not in C.ROLE_TYPES:
        return None
    dev = raw.get("device_id") or None
    if dev is not None and not (isinstance(dev, str) and DEVICE_ID_RE.match(dev)):
        return None
    return ManualEntry(raw["role"], dev)


class ManualIdentity:
    """sites.toml defaults, overridden per ip by out/<site>/identity.json (written by the UI)."""

    def __init__(self, defaults: dict, path: str) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._defaults = {ip: e for ip, raw in (defaults or {}).items()
                          if IPV4_RE.match(str(ip)) and (e := parse_entry(raw))}
        self._saved: dict[str, Optional[ManualEntry]] = {}  # None = user cleared a toml default
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        for ip, raw in (data.items() if isinstance(data, dict) else ()):
            if IPV4_RE.match(str(ip)):
                self._saved[ip] = parse_entry(raw)

    def entries(self) -> dict[str, ManualEntry]:
        with self._lock:
            merged = {**self._defaults, **self._saved}
            return {ip: e for ip, e in merged.items() if e is not None}

    def set(self, ip: str, role: str, device_id: Optional[str]) -> None:
        """role "" clears the mapping. Raises ValueError on bad input."""
        if not IPV4_RE.match(ip):
            raise ValueError("invalid ip")
        entry = None
        if role:
            entry = parse_entry({"role": role, "device_id": device_id})
            if entry is None:
                raise ValueError("invalid role or device_id")
        with self._lock:
            self._saved[ip] = entry
            out = {k: ({"role": e.role, **({"device_id": e.device_id} if e.device_id else {})} if e else None)
                   for k, e in self._saved.items() if e is not None or k in self._defaults}  # null = cleared default
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self._path)


class IdentityTracker:
    """Fed with every tap/orc event (under the pipeline lock); `correlated()` is called from the discover thread."""

    def __init__(self, window_s: float = C.CORRELATE_WINDOW_S, keep: int = C.CORRELATE_KEEP) -> None:
        self._window = window_s
        self._lock = threading.Lock()
        self._flow_ip: OrderedDict[str, str] = OrderedDict()
        self._tap: deque = deque(maxlen=keep)  # (t, "open"|"close", ip)
        self._orc: deque = deque(maxlen=keep)  # (t, "open"|"close", dev)
        self._info: dict[str, tuple[Optional[str], Optional[str]]] = {}  # dev -> (room, type) from ORC registered
        self._bursts: deque = deque(maxlen=keep)  # (t, ip) first frame of each downlink TTS burst
        self._burst_last: dict[str, float] = {}  # flow -> time of its latest burst frame
        self._tts_orc: deque = deque(maxlen=keep)  # (t, dev, room) ORC `[tts]` lines

    def _add_burst(self, ev: dict, flow: str) -> None:
        big = (ev.get("kind") in ("frame", "text") and ev.get("dir") == "down"
               and (ev.get("wire_bytes") or 0) >= C.TTS_BURST_MIN_BYTES)
        if not big or flow not in self._flow_ip:
            return
        last = self._burst_last.get(flow)
        self._burst_last[flow] = ev["t"]
        if last is None or ev["t"] - last > C.TTS_BURST_GROUP_S:
            self._bursts.append((ev["t"], self._flow_ip[flow]))

    def add_tap(self, ev: dict) -> None:
        kind, flow = ev.get("kind"), ev.get("flow")
        with self._lock:
            self._add_burst(ev, flow)
            if kind == "flow_open" and ev.get("peer"):
                self._flow_ip[flow] = ev["peer"].rsplit(":", 1)[0]
                if len(self._flow_ip) > MAX_FLOWS_KEPT:
                    self._flow_ip.popitem(last=False)
                if not ev.get("midstream"):  # a mid-stream open is the tap start time, not a connect time
                    self._tap.append((ev["t"], "open", self._flow_ip[flow]))
            elif kind == "flow_close" and ev.get("cause") != "tap_stop" and flow in self._flow_ip:
                self._tap.append((ev["t"], "close", self._flow_ip[flow]))

    def flow_peer_ip(self, flow: Optional[str]) -> Optional[str]:
        with self._lock:
            return self._flow_ip.get(flow)

    def add_orc(self, ev: dict) -> None:
        name, dev = ev.get("ev"), ev.get("dev")
        if not dev or "t" not in ev:
            return
        with self._lock:
            if name == "tts":
                self._tts_orc.append((ev["t"], dev, ev.get("room")))
            if name == "registered":
                self._info[dev] = (ev.get("room"), ev.get("type"))
                self._orc.append((ev["t"], "open", dev))
            elif name == "ws_closed":
                self._orc.append((ev["t"], "close", dev))

    def dev_info(self, dev: str) -> tuple[Optional[str], Optional[str]]:
        with self._lock:
            return self._info.get(dev, (None, None))

    def correlated(self) -> dict[str, Ident]:
        """ip -> device where tap and ORC events of the same kind fall within the window and pair uniquely."""
        with self._lock:
            tap, orc, info = list(self._tap), list(self._orc), dict(self._info)
        votes: dict[tuple[str, str], int] = {}
        for t, kind, ip in tap:
            near = [(t2, d) for t2, k2, d in orc if k2 == kind and abs(t2 - t) <= self._window]
            if len({d for _, d in near}) != 1:
                continue
            t2, dev = near[0]
            ips = {i for t3, k3, i in tap if k3 == kind and abs(t3 - t2) <= self._window}  # near the log line
            if len(ips) == 1:
                votes[(ip, dev)] = votes.get((ip, dev), 0) + 1
        out: dict[str, Ident] = {}
        for ip in {ip for ip, _ in votes}:
            ranked = sorted(((n, d) for (i, d), n in votes.items() if i == ip), reverse=True)
            if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
                continue  # tie: ambiguous
            room, dtype = info.get(ranked[0][1], (None, None))
            out[ip] = Ident(ranked[0][1], room, dtype)
        return out

    def tts_burst(self) -> dict[str, Ident]:
        """ip -> device: a downlink TTS burst and exactly one ORC `[tts]` line pair up within the window, and no
        other burst competes for that line. Accepted at TTS_BURST_MIN_VOTES matches, or 1 if one device ever spoke."""
        with self._lock:
            bursts, tts, info = list(self._bursts), list(self._tts_orc), dict(self._info)
        votes: dict[tuple[str, str], int] = {}
        for t, ip in bursts:
            near = [(t2, d) for t2, d, _ in tts if abs(t2 - t) <= self._window]
            if len({d for _, d in near}) != 1:
                continue
            t2, dev = near[0]
            if len({i for t3, i in bursts if abs(t3 - t2) <= self._window}) == 1:  # the line is not shared
                votes[(ip, dev)] = votes.get((ip, dev), 0) + 1
        only_one_spoke = len({d for _, d, _ in tts}) == 1
        rooms = {d: r for _, d, r in tts}
        out: dict[str, Ident] = {}
        for ip in {ip for ip, _ in votes}:
            ranked = sorted(((n, d) for (i, d), n in votes.items() if i == ip), reverse=True)
            if len(ranked) > 1 and ranked[0][0] == ranked[1][0]:
                continue
            n, dev = ranked[0]
            if n >= C.TTS_BURST_MIN_VOTES or (n >= 1 and only_one_spoke):
                room, dtype = info.get(dev, (rooms.get(dev), None))
                out[ip] = Ident(dev, room or rooms.get(dev), dtype)
        return out
