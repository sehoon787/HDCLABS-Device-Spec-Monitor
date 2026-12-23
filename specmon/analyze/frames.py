"""디코드 못 한 `frame` 이벤트(연결 중간에 시작한 압축 흐름)까지 쓰는 흐름별 통계.

담당: 흐름·방향별 fps, wire kbps, 도착 간격 p50/p95/p99/max, 간격 초과 횟수. flow→기기는 flow_open.peer IP 를
  (ip→dev 매핑·register 로) 찾는다. 못 찾으면 IP 로 남긴다.
담당하지 않음: 디코드된 오디오의 레벨·seq(uplink.py).
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from specmon import constants as C
from specmon.analyze.stats import percentiles, rounded

FRAME_KINDS = ("frame", "audio", "relay", "binary")


def flow_ips(tap_events: list[dict]) -> dict[str, str]:
    return {e["flow"]: e["peer"].rsplit(":", 1)[0] for e in tap_events
            if e.get("kind") == "flow_open" and e.get("peer")}


def ip_to_dev(tap_events: list[dict], extra: Optional[dict[str, str]] = None) -> dict[str, str]:
    """ip -> device_id from register events on flows whose peer is known, plus caller hints (discover/ORC)."""
    ips = flow_ips(tap_events)
    out = dict(extra or {})
    for e in tap_events:
        if e.get("kind") == "text" and e.get("type") == "register" and e.get("flow") in ips:
            out.setdefault(ips[e["flow"]], e.get("device_id") or e.get("dev"))
    return {ip: dev for ip, dev in out.items() if dev}


def flow_frame_stats(tap_events: list[dict], ip_dev: Optional[dict[str, str]] = None) -> list[dict]:
    ips = flow_ips(tap_events)
    hints = ip_to_dev(tap_events, ip_dev)
    groups: dict[tuple[str, str], list[dict]] = {}
    for e in tap_events:
        if e.get("kind") in FRAME_KINDS and e.get("dir") in ("up", "down") and "wire_bytes" in e and "flow" in e:
            groups.setdefault((e["flow"], e["dir"]), []).append(e)
    out = []
    for (flow, direction), evs in sorted(groups.items()):
        evs.sort(key=lambda e: e["t"])
        t = np.array([e["t"] for e in evs])
        wire = sum(e["wire_bytes"] for e in evs)
        span = float(t[-1] - t[0])
        iv = np.diff(t) * 1000.0
        ip = ips.get(flow)
        dev = next((e["dev"] for e in evs if e.get("dev")), None) or hints.get(ip)
        out.append({
            "flow": flow, "peer_ip": ip, "dev": dev, "dir": direction, "frames": len(evs),
            "decoded_frames": sum(1 for e in evs if e["kind"] != "frame"),
            "span_s": rounded(span), "fps": rounded((len(evs) - 1) / span) if span > 0 else None,
            "wire_kbps": rounded(wire * 8 / 1000.0 / span) if span > 0 else None,
            "wire_bytes_p50": float(np.percentile([e["wire_bytes"] for e in evs], 50)),
            "interarrival_ms": {**percentiles(iv, C.PERCENTILES), "max": rounded(iv.max()) if iv.size else None},
            "gap_counts": {">%dms" % th: int((iv > th).sum()) for th in C.GAP_THRESHOLDS_MS}})
    return out
