"""단말 샘플(devsample) 분석 — CPU%·앱 CPU·주파수·PSS·네트워크·온도.

담당: 연속 샘플 간 CPU%/네트워크율 계산, 앱 스레드 분류 합산, 기기별 집계, UI 용 최신 뷰.
담당하지 않음: 샘플 수집(device 패키지), 리포트 문장(report). 이 값은 현 T527 실측이며 MCU 환산이 아니다.
"""
from __future__ import annotations

import re
from typing import Optional

import numpy as np

from specmon import constants as C
from specmon.analyze.stats import rounded
from specmon.device.parsers import CpuTimes, cpu_percent

CLASS_RES = {name: re.compile(rx, re.I) for name, rx in C.THREAD_CLASSES.items()}


def classify_thread(name: str) -> str:
    for cls, rx in CLASS_RES.items():
        if rx.search(name):
            return cls
    return "other"


def _times(pair) -> CpuTimes:
    return CpuTimes(int(pair[0]), int(pair[1]))


def cpu_pcts(prev: dict, cur: dict) -> Optional[tuple[float, list[Optional[float]]]]:
    if "stat" not in prev or "stat" not in cur:
        return None
    total = cpu_percent(_times(prev["stat"]["total"]), _times(cur["stat"]["total"]))
    if total is None:
        return None
    cores = [cpu_percent(_times(a), _times(b)) for a, b in zip(prev["stat"]["cores"], cur["stat"]["cores"])]
    return total, cores


def net_rates_kbps(prev: dict, cur: dict) -> dict[str, dict]:
    dt = cur["t"] - prev["t"]
    out = {}
    if dt <= 0:
        return out
    for iface, (rx, tx) in cur.get("net", {}).items():
        if iface in prev.get("net", {}):
            prx, ptx = prev["net"][iface]
            if rx >= prx and tx >= ptx:
                out[iface] = {"rx_kbps": round((rx - prx) * 8 / 1000 / dt, 2),
                              "tx_kbps": round((tx - ptx) * 8 / 1000 / dt, 2)}
    return out


def app_threads(rec: dict) -> list[dict]:
    pid = rec.get("app", {}).get("pid")
    return [t for t in rec.get("threads", []) if pid is not None and t["pid"] == pid]


def derive_view(prev: Optional[dict], cur: dict) -> dict:
    """Latest-sample view for the UI (prev may be None on the first sample)."""
    view: dict = {"t": cur["t"], "load": cur.get("load"), "app": cur.get("app"),
                  "freq_khz": cur.get("freq_khz"), "temp_c_max": max(cur["temp_c"]) if cur.get("temp_c") else None}
    mem = cur.get("mem", {})
    if mem.get("MemTotal") and "MemAvailable" in mem:
        view["mem_used_pct"] = round(100.0 * (1 - mem["MemAvailable"] / mem["MemTotal"]), 1)
        view["mem_available_kb"] = mem["MemAvailable"]
    pcts = cpu_pcts(prev, cur) if prev else None
    view["cpu_total_pct"], view["cores_pct"] = pcts if pcts else (None, [])
    view["net_kbps"] = net_rates_kbps(prev, cur) if prev else {}
    threads = sorted(cur.get("threads", []), key=lambda t: t["cpu"], reverse=True)
    view["top_threads"] = threads[:C.TOP_THREADS_SHOWN]
    view["app_cpu_top_pct"] = round(sum(t["cpu"] for t in app_threads(cur)), 1) if cur.get("app") else None
    return view


def _dist(values: list[float]) -> dict:
    if not values:
        return {"n": 0}
    arr = np.asarray(values, dtype=float)
    return {"n": len(values), "mean": rounded(arr.mean()), "p95": rounded(np.percentile(arr, 95)),
            "max": rounded(arr.max())}


def device_metrics(samples: list[dict], errors: Optional[list[dict]] = None) -> dict:
    samples = sorted(samples, key=lambda s: s["t"])
    total, per_class, app_sum, freq_mean, rx, tx = [], {}, [], [], [], []
    for prev, cur in zip(samples, samples[1:]):
        pcts = cpu_pcts(prev, cur)
        if pcts:
            total.append(pcts[0])
        for iface, rate in net_rates_kbps(prev, cur).items():
            rx.append(rate["rx_kbps"])
            tx.append(rate["tx_kbps"])
    for cur in samples:
        threads = app_threads(cur)
        if cur.get("app") and threads:
            app_sum.append(sum(t["cpu"] for t in threads))
            for cls in (*CLASS_RES, "other"):
                per_class.setdefault(cls, []).append(sum(t["cpu"] for t in threads
                                                         if classify_thread(t["name"]) == cls))
        if cur.get("freq_khz"):
            freq_mean.append(float(np.mean(cur["freq_khz"])))
    ncores = max((len(s["stat"]["cores"]) for s in samples if "stat" in s), default=0)
    pss = [s["app"]["pss_kb"] for s in samples if s.get("app", {}).get("pss_kb")]
    temps = [max(s["temp_c"]) for s in samples if s.get("temp_c")]
    err_counts: dict[str, int] = {}
    for e in errors or []:
        err_counts[e["probe"]] = err_counts.get(e["probe"], 0) + 1
    freq_max = max((max(s["freq_khz"]) for s in samples if s.get("freq_khz")), default=None)
    return {
        "samples": len(samples), "ncores": ncores,
        "span_s": rounded(samples[-1]["t"] - samples[0]["t"]) if samples else 0,
        "cpu_total_pct": _dist(total),
        "app_cpu_top_pct": {**_dist(app_sum), "note": "top %CPU 합, 코어 1개 = 100"},
        "app_cpu_of_machine_pct": _dist([v / ncores for v in app_sum]) if ncores else {"n": 0},
        "app_cpu_by_class_top_pct": {c: _dist(v) for c, v in per_class.items()},
        "freq_khz_mean_of_cores": _dist(freq_mean), "freq_khz_max_seen": freq_max,
        "app_pss_kb": _dist([float(v) for v in pss]),
        "net_rx_kbps": _dist(rx), "net_tx_kbps": _dist(tx),
        "temp_c_max": _dist(temps), "probe_errors": err_counts,
    }
