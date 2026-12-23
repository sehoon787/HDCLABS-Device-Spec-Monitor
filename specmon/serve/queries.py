"""UI/저장용 조회 — SQLite 시계열을 JSON 친화 모양으로 바꾼다.

담당: 구간 시계열(해상도 자동), 상태별 집계, 실시간 스펙 패널.
담당하지 않음: 저장(store), 화면(ui). 모두 읽기 전용이다.
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from specmon import constants as C
from specmon.analyze.series import IPV4_KEY
from specmon.analyze.states import state_table
from specmon.report.live_spec import live_spec
from specmon.report.spec_tiers import device_tiers, merge_worst
from specmon.store.tsdb import COLUMNS, Tsdb

OVERVIEW_WINDOW_S = 60  # live numbers = last minute of one-second rows
STALE_S = 120  # a device without rows for this long is not "live"


def series_payload(db: Tsdb, dev: str, t0: float, t1: float) -> dict:
    res, rows = db.query(dev, t0, t1)
    return {"res": res, "t": [r["t"] for r in rows], "cols": {c: [r[c] for r in rows] for c in COLUMNS},
            "tts": db.tts(dev, t0, t1)}


def states_payload(db: Tsdb, dev: str, t0: float, t1: float) -> dict:
    return state_table(db.query(dev, t0, t1, res=1)[1])


def spec_payload(db: Tsdb, dev: str, t0: float, t1: float) -> dict:
    rows = db.query(dev, t0, t1, res=1)[1]
    return {"seconds": len(rows), "rows": live_spec(rows, db.tts(dev, t0, t1))}


def _mean(values: list) -> Optional[float]:
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def _p99(values: list) -> Optional[float]:
    vals = [v for v in values if v is not None]
    return round(float(np.percentile(vals, 99)), 1) if vals else None


def _device_row(db: Tsdb, dev: dict, health: Optional[dict], now: float) -> dict:
    tail = db.tail(dev["key"], OVERVIEW_WINDOW_S)
    row = {"key": dev["key"], "label": dev["label"], "debug": dev.get("debug"), "health": health,
           "ip": dev.get("ip"), "dev": dev.get("dev"), "source": dev.get("source"),
           "tip": dev.get("tip"),
           "tts": db.last_tts(dev["key"]), "state": None, "age_s": None}
    if not tail:
        return row
    last, recent = tail[-1], tail[-10:]
    active = [r["wire_kbps"] for r in tail if r.get("uplink_active")]

    def mean(col: str, rows: list = recent) -> Optional[float]:
        return _mean([r[col] for r in rows])

    row.update({"state": last["state"], "age_s": round(now - last["t"], 1), "cpu_total": mean("cpu_total"),
                "cpu_app": mean("cpu_app"), "pss_kb": last["pss_kb"] or mean("pss_kb", tail),
                "net_rx_kbps": mean("net_rx_kbps"), "net_tx_kbps": mean("net_tx_kbps"), "fps": mean("fps"),
                "wire_kbps": _mean(active[-10:]), "gap_p99_ms": _p99([r["gap_max_ms"] for r in tail]),
                "seq_lost": int(sum(r["seq_lost"] or 0 for r in tail)), "rms_dbfs": mean("rms_dbfs", tail)})
    return row


def _is_online(db: Tsdb, r: dict) -> bool:
    """Live and not disconnected; a flow-keyed (IP) row also needs uplink frames in its last few seconds."""
    if r["state"] is None or (r["age_s"] or 0) >= STALE_S or r["state"] == C.STATE_DISCONNECTED:
        return False
    if IPV4_KEY.match(r["key"]):
        return any(x.get("fps") for x in db.tail(r["key"], C.ONLINE_FRAME_WINDOW_S))
    return True


def _online_devices(db: Tsdb, rows: list[dict]) -> int:
    """Physical devices online: an IP row whose address belongs to a device-id row is that one device."""
    ip_dev = {r["ip"]: r["dev"] for r in rows if r["ip"] and r["dev"] and r["dev"] != r["ip"]}
    return len({ip_dev.get(r["ip"]) or r["dev"] or r["key"] for r in rows if _is_online(db, r)})


def overview_payload(db: Tsdb, devices: list[dict], health: dict[str, dict], t0: float, t1: float,
                     now: float) -> dict:
    rows = [_device_row(db, d, health.get(d["key"]), now) for d in devices]
    live = [r for r in rows if r["state"] is not None and (r["age_s"] or 0) < STALE_S]
    concurrent: dict[int, int] = {}
    for d in devices:
        for r in db.query(d["key"], t0, t1)[1]:
            if r["state"] in (C.STATE_TTS_RX, C.STATE_TTS_PLAYING):
                concurrent[r["t"]] = concurrent.get(r["t"], 0) + 1
    peak_t = max(concurrent, key=concurrent.get) if concurrent else None
    for r in rows:
        r["online"] = _is_online(db, r)
    summary = {"devices": len(rows), "online": _online_devices(db, rows),
               "uplink_kbps_total": round(sum(r["wire_kbps"] or 0 for r in live), 1),
               "playing_now": sum(1 for r in live if r["state"] in (C.STATE_TTS_RX, C.STATE_TTS_PLAYING)),
               "max_concurrent_playing": max(concurrent.values()) if concurrent else 0, "max_concurrent_at": peak_t}
    return {"summary": summary, "rows": rows}


def overlay_payload(db: Tsdb, devices: list[dict], t0: float, t1: float) -> dict:
    return {"devices": [{"key": d["key"], "label": d["label"], **series_payload(db, d["key"], t0, t1)}
                        for d in devices]}


def _concurrent_peak(db: Tsdb, keys: list[str], t0: float, t1: float) -> int:
    seconds: dict[int, int] = {}
    for key in keys:
        for r in db.query(key, t0, t1, res=1)[1]:
            if r["state"] in (C.STATE_TTS_RX, C.STATE_TTS_PLAYING):
                seconds[r["t"]] = seconds.get(r["t"], 0) + 1
    return max(seconds.values()) if seconds else 0


def spec_tiers_payload(db: Tsdb, device: str, keys: list[str], freq_khz: dict[str, list], t0: float, t1: float) -> dict:
    """device == "all": worst device per metric. `keys` = known device keys, `freq_khz` = latest cur_freq per key."""
    chosen = keys if device == "all" else [device]
    concurrent = _concurrent_peak(db, keys, t0, t1) if device == "all" else None
    per_device = [device_tiers(db.query(k, t0, t1, res=1)[1], db.tts(k, t0, t1), freq_khz.get(k), concurrent)
                  for k in chosen]
    return {"device": device, "devices": chosen, "from": t0, "to": t1, "groups": merge_worst(per_device)}
