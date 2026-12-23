"""학습된 ip↔기기 id 매핑의 영속 저장과 재생 — `serve` 를 다시 띄워도 정체성을 잃지 않는다.

담당: register·tts_burst·상관으로 배운 매핑을 `out/<site>/identity-learned.json` 에 출처·최초/최근 관측·증거 시각과
  함께 저장·복원, 오늘·어제 저장된 tap/orc JSONL 의 flow_open·register·registered 재생(용량 상한), TTL 판정,
  더 최신 register 의 모순 교체(로그).
담당하지 않음: 수동 지정(identity.py ManualIdentity), 상관 계산(IdentityTracker), 최종 병합(discover.label_peers).
"""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Optional

from specmon import constants as C
from specmon.device.identity import IPV4_RE, IdentityTracker

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class LearnedEntry:
    dev: str
    room: Optional[str]
    device_type: Optional[str]
    source: str  # key of C.LEARNED_SOURCE_RANK
    first_seen: float
    last_seen: float
    evidence_t: float  # event time of the evidence that set the current dev/source


def _parse(raw: object) -> Optional[LearnedEntry]:
    try:
        e = LearnedEntry(raw["dev"], raw.get("room"), raw.get("device_type"), raw["source"],
                         float(raw["first_seen"]), float(raw["last_seen"]), float(raw["evidence_t"]))
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    return e if isinstance(e.dev, str) and e.source in C.LEARNED_SOURCE_RANK else None


class LearnedStore:
    def __init__(self, path: str, ttl_s: float = C.LEARNED_TTL_S) -> None:
        self._path, self._ttl = Path(path), ttl_s
        self._lock = threading.Lock()
        self._entries: dict[str, LearnedEntry] = {}
        self._dirty = False
        try:
            data = json.loads(self._path.read_text(encoding="utf-8")).get("entries", {})
        except (OSError, ValueError, AttributeError):
            data = {}
        for ip, raw in (data.items() if isinstance(data, dict) else ()):
            entry = _parse(raw)
            if entry and IPV4_RE.match(str(ip)):
                self._entries[ip] = entry

    def learn(self, ip: str, dev: str, room: Optional[str], device_type: Optional[str], source: str, t: float) -> None:
        """Same device: refresh. Different device: a source of equal or higher rank with newer evidence replaces it."""
        if not (IPV4_RE.match(ip) and dev and source in C.LEARNED_SOURCE_RANK):
            return
        with self._lock:
            old = self._entries.get(ip)
            if old is None:
                self._entries[ip] = LearnedEntry(dev, room, device_type, source, t, t, t)
                self._dirty = True
            elif old.dev == dev:
                rank_up = C.LEARNED_SOURCE_RANK[source] >= C.LEARNED_SOURCE_RANK[old.source]  # same rank also counts
                self._entries[ip] = LearnedEntry(
                    dev, room or old.room, device_type or old.device_type, source if rank_up else old.source,
                    min(old.first_seen, t), max(old.last_seen, t),
                    max(old.evidence_t, t) if rank_up else old.evidence_t)
                self._dirty = self._dirty or old.room != (room or old.room) or t > old.last_seen + 60 or (
                    rank_up and source != old.source)
            elif (C.LEARNED_SOURCE_RANK[source] >= C.LEARNED_SOURCE_RANK[old.source] and t > old.evidence_t):
                log.warning("identity %s: %s (%s) replaced by %s (%s)", ip, old.dev, old.source, dev, source)
                self._entries[ip] = LearnedEntry(dev, room, device_type, source, t, t, t)
                self._dirty = True
            # else: lower-ranked or older evidence never overrides

    def active(self, now: float, streaming: Iterable[str] = ()) -> dict[str, LearnedEntry]:
        """Mappings usable now: the ip currently streams, or it was last seen within the TTL."""
        live = set(streaming)
        with self._lock:
            return {ip: e for ip, e in self._entries.items() if ip in live or now - e.last_seen <= self._ttl}

    def save_if_dirty(self) -> None:
        with self._lock:
            if not self._dirty:
                return
            out = {"version": 1, "entries": {ip: asdict(e) for ip, e in sorted(self._entries.items())}}
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
            tmp.replace(self._path)
            self._dirty = False


def observe_register(store: LearnedStore, tracker: IdentityTracker, ev: dict) -> bool:
    """A tap `register` event on a flow whose peer ip the tracker saw open: learn ip -> device."""
    ip = tracker.flow_peer_ip(ev.get("flow"))
    dev = ev.get("device_id") or ev.get("dev")
    if ip and dev and ev.get("type") == "register" and "t" in ev:
        store.learn(ip, dev, ev.get("room_id"), ev.get("device_type"), "register", ev["t"])
        return True
    return False


def _replay_files(root: Path, site: str, source: str, now: float, utc_offset_hours: float) -> list[Path]:
    local = datetime.fromtimestamp(now, timezone(timedelta(hours=utc_offset_hours)))
    files: list[Path] = []
    for back in range(C.REPLAY_DAYS - 1, -1, -1):  # oldest day first
        day = root / site / (local - timedelta(days=back)).strftime("%Y%m%d")
        files.extend(sorted(day.glob("%s-*.jsonl" % source)))
    return files


def _newest_within(files: list[Path], budget: int) -> list[Path]:
    chosen: list[Path] = []
    for path in reversed(files):
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > budget:
            break
        budget -= size
        chosen.append(path)
    return chosen[::-1]


def _events(paths: Iterable[Path], needles: tuple[str, ...]) -> Iterable[dict]:
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if any(n in line for n in needles):
                        try:
                            yield json.loads(line)
                        except ValueError:
                            continue
        except OSError:
            continue


def replay(store: LearnedStore, tracker: IdentityTracker, root: str, site: str, now: float,
           utc_offset_hours: float, max_bytes: int = C.REPLAY_MAX_BYTES) -> int:
    """Feeds stored tap (flow_open/flow_close/register) and ORC (registered/ws_closed) events to `tracker` and
    learns every register. Read-only on disk. Returns the number of register events learned."""
    r = Path(root)
    tap = _newest_within(_replay_files(r, site, "tap", now, utc_offset_hours), max_bytes // 2)
    orc = _newest_within(_replay_files(r, site, "orc", now, utc_offset_hours), max_bytes // 2)
    merged = sorted(
        [e for e in _events(tap, ('"flow_open"', '"flow_close"', '"register"')) if "t" in e]
        + [e for e in _events(orc, ('"registered"', '"ws_closed"')) if "t" in e], key=lambda e: e["t"])
    learned = 0
    for ev in merged:
        if ev.get("kind") == "orc":
            tracker.add_orc(ev)
            continue
        tracker.add_tap(ev)
        learned += observe_register(store, tracker, ev)
    return learned
