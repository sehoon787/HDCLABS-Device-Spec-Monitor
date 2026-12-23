"""상태별 부하 집계 — 초 단위 행(series.py)을 상태별로 묶어 CPU·메모리·네트워크 분포를 낸다.

담당: 상태별 p50/p95/max, stream_idle 대비 차이, TTS 재생 + 마이크 송신 동시 구간의 절대 최대치와 시각.
담당하지 않음: 행 생성(series.py), 화면. 값은 현 T527 실측이며 MCU 환산이 아니다.
"""
from __future__ import annotations

from typing import Iterable, Optional

import numpy as np

from specmon import constants as C
from specmon.analyze.stats import rounded

THREAD_COLS = ("thr_audio", "thr_ws", "thr_media", "thr_other")


def _vals(rows: Iterable[dict], col: str) -> list[float]:
    return [r[col] for r in rows if r.get(col) is not None]


def _dist(values: list[float]) -> dict:
    if not values:
        return {"n": 0}
    arr = np.asarray(values, dtype=float)
    return {"n": len(values), "p50": rounded(np.percentile(arr, 50)), "p95": rounded(np.percentile(arr, 95)),
            "max": rounded(arr.max())}


def _p(rows: list[dict], col: str, q: float) -> Optional[float]:
    vals = _vals(rows, col)
    return rounded(np.percentile(vals, q)) if vals else None


def _state_stats(rows: list[dict]) -> dict:
    return {"seconds": len(rows), "cpu_total": _dist(_vals(rows, "cpu_total")),
            "cpu_app": _dist(_vals(rows, "cpu_app")),
            "threads_p50": {c: _p(rows, c, 50) for c in THREAD_COLS},
            "pss_kb": {"p50": _p(rows, "pss_kb", 50), "max": rounded(max(_vals(rows, "pss_kb"), default=None))},
            "net_tx_kbps_p50": _p(rows, "net_tx_kbps", 50), "net_rx_kbps_p50": _p(rows, "net_rx_kbps", 50),
            "uplink_fps_p50": _p(rows, "fps", 50), "gap_max_ms_p99": _p(rows, "gap_max_ms", 99),
            "seq_lost": int(sum(_vals(rows, "seq_lost"))),
            "rms_dbfs_mean": rounded(float(np.mean(_vals(rows, "rms_dbfs"))) if _vals(rows, "rms_dbfs") else None)}


def concurrent_peak(rows: list[dict]) -> Optional[dict]:
    """TTS in flight (rx or playing) while the mic uplink is streaming: absolute worst second."""
    both = [r for r in rows if r["state"] in (C.STATE_TTS_RX, C.STATE_TTS_PLAYING) and r.get("uplink_active")]
    if not both:
        return None
    with_cpu = [r for r in both if r.get("cpu_total") is not None]
    top = max(with_cpu, key=lambda r: r["cpu_total"]) if with_cpu else both[0]
    return {"seconds": len(both), "t": top["t"], "cpu_total": rounded(top.get("cpu_total")),
            "cpu_app": rounded(max(_vals(both, "cpu_app"), default=None)),
            "pss_kb_max": rounded(max(_vals(both, "pss_kb"), default=None)),
            "net_tx_kbps_max": rounded(max(_vals(both, "net_tx_kbps"), default=None)),
            "net_rx_kbps_max": rounded(max(_vals(both, "net_rx_kbps"), default=None))}


def _flat(st: dict) -> dict:
    return {"cpu_total_p50": st["cpu_total"].get("p50"), "cpu_app_p50": st["cpu_app"].get("p50"),
            "net_tx_kbps_p50": st["net_tx_kbps_p50"], "net_rx_kbps_p50": st["net_rx_kbps_p50"]}


def _sub(a: Optional[float], b: Optional[float]) -> Optional[float]:
    return None if a is None or b is None else rounded(a - b)


def state_table(rows: list[dict]) -> dict:
    by_state: dict[str, list[dict]] = {s: [] for s in C.STATE_ORDER}
    for r in rows:
        by_state.setdefault(r["state"], []).append(r)
    states = {s: _state_stats(rs) for s, rs in by_state.items() if rs}
    base = states.get(C.STATE_IDLE)
    delta: dict = {}
    if base:
        for name, st in states.items():
            if name != C.STATE_IDLE:
                delta[name] = {k: _sub(v, _flat(base)[k]) for k, v in _flat(st).items()}
    return {"seconds": len(rows), "states": states, "delta_vs_idle": delta, "concurrent_peak": concurrent_peak(rows)}
