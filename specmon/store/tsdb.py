"""초 단위 시계열을 1 s / 10 s / 60 s 로 내려 담는 SQLite(stdlib) 저장소.

담당: 행 저장(해상도별 다운샘플), 구간 조회(점 수 상한에 맞는 해상도 자동 선택), TTS 기록 저장.
담당하지 않음: 행 생성(analyze/series.py), 원본 보관(jsonl). 컬럼 목록은 COLUMNS 가 단일 출처다.
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Optional

import numpy as np

from specmon import constants as C

NUM_MEAN = ("fps", "wire_kbps", "rx_fps", "rx_kbps", "rms_dbfs", "cpu_total", "cpu_app", "thr_audio", "thr_ws",
            "thr_media", "thr_other", "pss_kb", "net_rx_kbps", "net_tx_kbps")
NUM_MAX = ("gap_max_ms", "wake", "playing", "uplink_active", "cores_busy")
NUM_SUM = ("seq_lost",)
NUM_COLS = NUM_MEAN + NUM_MAX + NUM_SUM
COLUMNS = ("state",) + NUM_COLS
SCHEMA = ("CREATE TABLE IF NOT EXISTS series (res INTEGER, t INTEGER, dev TEXT, state TEXT, %s, "
          "PRIMARY KEY (res, t, dev))" % ", ".join("%s REAL" % c for c in NUM_COLS))
TTS_SCHEMA = ("CREATE TABLE IF NOT EXISTS tts (t REAL, dev TEXT, wire_bytes INTEGER, decoded_bytes INTEGER, "
              "duration_ms REAL, sample_rate INTEGER)")


def _agg(values: list[Optional[float]], kind: str) -> Optional[float]:
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    if kind == "max":
        return max(vals)
    return float(sum(vals)) if kind == "sum" else float(np.mean(vals))


def downsample(rows: list[dict], res_s: int) -> list[dict]:
    """Rows of one device (1 s each) -> one row per res_s bucket. State = highest-priority state in the bucket."""
    buckets: dict[int, list[dict]] = {}
    for r in rows:
        buckets.setdefault(int(r["t"]) // res_s * res_s, []).append(r)
    out = []
    for t0, rs in sorted(buckets.items()):
        states = {r["state"] for r in rs}
        row = {"t": t0, "dev": rs[0]["dev"],
               "state": next((s for s in C.STATE_ORDER if s in states), C.STATE_IDLE)}
        for col in NUM_MEAN:
            row[col] = _agg([r.get(col) for r in rs], "mean")
        for col in NUM_MAX:
            row[col] = _agg([r.get(col) for r in rs], "max")
        for col in NUM_SUM:
            row[col] = _agg([r.get(col) for r in rs], "sum")
        out.append(row)
    return out


def pick_resolution(span_s: float, max_points: int = C.QUERY_MAX_POINTS) -> int:
    for res in C.RESOLUTIONS_S:
        if span_s / res <= max_points:
            return res
    return C.RESOLUTIONS_S[-1]


class Tsdb:
    def __init__(self, path: str) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._lock = threading.Lock()
        self._pending: dict[tuple[int, str], list[dict]] = {}
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")  # `specmon save` reads while `serve` writes
            self._db.execute(SCHEMA)
            have = {r[1] for r in self._db.execute("PRAGMA table_info(series)")}
            for col in NUM_COLS:  # databases written before a column existed
                if col not in have:
                    self._db.execute("ALTER TABLE series ADD COLUMN %s REAL" % col)
            self._db.execute(TTS_SCHEMA)
            self._db.commit()

    def _insert(self, res: int, rows: list[dict]) -> None:
        marks = ",".join("?" * (3 + len(COLUMNS)))
        self._db.executemany("INSERT OR REPLACE INTO series (res, t, dev, %s) VALUES (%s)"
                             % (", ".join(COLUMNS), marks),
                             [(res, int(r["t"]), r["dev"], *(r.get(c) for c in COLUMNS)) for r in rows])

    def add(self, rows: list[dict]) -> None:
        """Rows are 1 s, time-ordered per device. 10 s / 60 s buckets are written when the next bucket starts."""
        with self._lock:
            self._insert(1, rows)
            for r in rows:
                for res in C.RESOLUTIONS_S[1:]:
                    buf = self._pending.setdefault((res, r["dev"]), [])
                    if buf and int(r["t"]) // res != int(buf[0]["t"]) // res:
                        self._insert(res, downsample(buf, res))
                        buf.clear()
                    buf.append(r)
            self._db.commit()

    def add_tts(self, dev: str, rec: dict) -> None:
        with self._lock:
            self._db.execute("INSERT INTO tts VALUES (?,?,?,?,?,?)",
                             (rec["t"], dev, rec.get("wire_bytes"), rec.get("decoded_bytes"),
                              rec.get("duration_ms"), rec.get("sample_rate")))
            self._db.commit()

    def devices(self) -> list[str]:
        with self._lock:
            return [r[0] for r in self._db.execute("SELECT DISTINCT dev FROM series ORDER BY dev")]

    def query(self, dev: str, t0: float, t1: float, max_points: int = C.QUERY_MAX_POINTS,
              res: Optional[int] = None) -> tuple[int, list[dict]]:
        res = res or pick_resolution(t1 - t0, max_points)
        with self._lock:
            cur = self._db.execute("SELECT t, %s FROM series WHERE res=? AND dev=? AND t>=? AND t<=? ORDER BY t"
                                   % ", ".join(COLUMNS), (res, dev, int(t0), int(t1)))
            rows = [dict(zip(("t", *COLUMNS), r)) for r in cur]
        return res, rows

    def tts(self, dev: str, t0: float, t1: float) -> list[dict]:
        with self._lock:
            cur = self._db.execute("SELECT t, wire_bytes, decoded_bytes, duration_ms, sample_rate FROM tts "
                                   "WHERE dev=? AND t>=? AND t<=? ORDER BY t", (dev, t0, t1))
            return [dict(zip(("t", "wire_bytes", "decoded_bytes", "duration_ms", "sample_rate"), r)) for r in cur]

    def tail(self, dev: str, n: int) -> list[dict]:
        """Newest n one-second rows of a device, oldest first."""
        with self._lock:
            cur = self._db.execute("SELECT t, %s FROM series WHERE res=1 AND dev=? ORDER BY t DESC LIMIT ?"
                                   % ", ".join(COLUMNS), (dev, n))
            rows = [dict(zip(("t", *COLUMNS), r)) for r in cur]
        return rows[::-1]

    def last_tts(self, dev: str) -> Optional[dict]:
        with self._lock:
            r = self._db.execute("SELECT t, wire_bytes, decoded_bytes, duration_ms, sample_rate FROM tts "
                                 "WHERE dev=? ORDER BY t DESC LIMIT 1", (dev,)).fetchone()
        return dict(zip(("t", "wire_bytes", "decoded_bytes", "duration_ms", "sample_rate"), r)) if r else None

    def time_span(self) -> Optional[tuple[int, int]]:
        with self._lock:
            lo, hi = self._db.execute("SELECT MIN(t), MAX(t) FROM series WHERE res=1").fetchone()
        return (lo, hi) if lo is not None else None

    def close(self) -> None:
        with self._lock:
            self._db.commit()
            self._db.close()
