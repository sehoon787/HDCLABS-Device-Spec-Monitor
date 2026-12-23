"""시간별 회전 JSONL 저장소.

담당: `<root>/<site>/<YYYYMMDD>/<source>-<HH>.jsonl` 에 이벤트를 덧붙이고, 시간 구간으로 다시 읽는다.
  IPv4 마스킹(ORC 로그 등) 옵션. 날짜·시 경계는 사이트 UTC 오프셋 기준이다.
담당하지 않음: 용량 제한(disk_guard), 시계열 집계(tsdb).
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator, Optional

IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
IPV4_MASK = "*.*.*.*"
HOUR_S = 3600


def mask_ipv4(text: str) -> str:
    return IPV4_RE.sub(IPV4_MASK, text)


def hour_path(root: Path, site: str, source: str, t: float, utc_offset_hours: float) -> Path:
    local = datetime.fromtimestamp(t, timezone(timedelta(hours=utc_offset_hours)))
    return Path(root) / site / local.strftime("%Y%m%d") / ("%s-%s.jsonl" % (source, local.strftime("%H")))


class HourlyJsonl:
    def __init__(self, root: str, site: str, source: str, utc_offset_hours: float, mask: bool = False) -> None:
        self.root, self.site, self.source = Path(root), site, source
        self._offset, self._mask = utc_offset_hours, mask
        self._lock = threading.Lock()
        self._path: Optional[Path] = None
        self._fh = None
        self.bytes_written = 0  # cumulative in this process (UI REC size)

    def append(self, rec: dict, t: Optional[float] = None) -> None:
        line = json.dumps(rec, ensure_ascii=False)
        if self._mask:
            line = mask_ipv4(line)
        path = hour_path(self.root, self.site, self.source, t if t is not None else rec["t"], self._offset)
        with self._lock:
            if path != self._path:
                self.close()
                path.parent.mkdir(parents=True, exist_ok=True)
                self._path, self._fh = path, open(path, "a", encoding="utf-8")
            self._fh.write(line + "\n")
            self.bytes_written += len(line.encode("utf-8")) + 1
            self._fh.flush()

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
        self._path, self._fh = None, None


def hour_files(root: str, site: str, source: str, t0: float, t1: float, utc_offset_hours: float) -> Iterator[Path]:
    """Existing hourly files of one source that can hold events in [t0, t1], oldest first."""
    seen: set[Path] = set()
    t = t0 - (t0 % HOUR_S)
    while t <= t1:
        path = hour_path(root, site, source, t, utc_offset_hours)
        if path not in seen and path.exists():
            seen.add(path)
            yield path
        t += HOUR_S


def read_range(root: str, site: str, source: str, t0: float, t1: float, utc_offset_hours: float) -> Iterator[dict]:
    """Events of one source with t0 <= t <= t1, time order within each hourly file."""
    for path in hour_files(root, site, source, t0, t1, utc_offset_hours):
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue  # truncated last line of a killed process
                if t0 <= rec.get("t", t0 - 1) <= t1:
                    yield rec
