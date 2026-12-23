"""분석 오케스트레이션 — 탭 JSONL + ORC 로그 JSONL → 기기별 지표 dict.

담당: 이벤트 분류, flow→dev 매핑 적용, 기기별 uplink/mic/tts/duty/connection 지표 조립.
담당하지 않음: 개별 지표 계산 세부(uplink/tts/duty), 리포트 산식(report).
"""
from __future__ import annotations

from typing import Optional

from specmon import constants as C
from specmon.analyze.compression import compression_metrics
from specmon.analyze.device import device_metrics
from specmon.analyze.duty import connection_metrics, duty_metrics, playback_intervals
from specmon.analyze.frames import flow_frame_stats, flow_ips
from specmon.analyze.mapping import map_flows
from specmon.analyze.stats import rounded
from specmon.analyze.tts import join_playbacks, play_events, tts_metrics
from specmon.analyze.uplink import mic_metrics, stream_frames, uplink_metrics


def capture_window(tap_events: list[dict]) -> tuple[float, float]:
    starts = [e["t"] for e in tap_events if e.get("event") == "tap_start"]
    stops = [e["t"] for e in tap_events if e.get("event") == "tap_stop"]
    times = [e["t"] for e in tap_events if "t" in e]
    return (min(starts) if starts else min(times), max(stops) if stops else max(times))


def analyze(tap_events: list[dict], orc_events: Optional[list[dict]] = None,
            utc_offset_hours: float = C.LOG_UTC_OFFSET_HOURS,
            device_events: Optional[list[dict]] = None) -> dict:
    orc = orc_events or []
    if not tap_events:
        return {"meta": {"empty": True}, "devices": {}}
    window = capture_window(tap_events)
    window_s = window[1] - window[0]
    flow_map = map_flows(tap_events, orc)
    per_dev: dict[str, list[dict]] = {}
    unmapped = set()
    for e in tap_events:
        flow = e.get("flow")
        if flow is None:
            continue
        if flow in flow_map:
            per_dev.setdefault(flow_map[flow]["dev"], []).append(e)
        else:
            unmapped.add(flow)
    devices = {}
    for dev, evs in sorted(per_dev.items()):
        info = next((m for m in flow_map.values() if m["dev"] == dev and m["device_type"]), {})
        frames = stream_frames(evs)
        plays = play_events(evs)
        joined = join_playbacks(plays, evs, orc, dev)
        max_down = max([e["wire_bytes"] for e in evs if e.get("dir") == "down"
                        and e.get("kind") in ("text", "binary", "relay", "audio")], default=0)
        spans = playback_intervals(joined)
        devices[dev] = {
            "device_type": info.get("device_type"), "room_id": info.get("room_id"),
            "firmware_version": info.get("firmware_version"),
            "uplink": uplink_metrics(frames, window_s), "mic": mic_metrics(frames),
            "tts": tts_metrics(joined, max_down, utc_offset_hours),
            "duty": duty_metrics(spans, frames, window_s),
            "compression": compression_metrics(evs),
            "connection": connection_metrics(dev, tap_events, flow_map, orc, window),
            "playbacks": joined,
        }
    stops = [e for e in tap_events if e.get("event") == "tap_stop"]
    return {
        "meta": {"capture_start": rounded(window[0], 3), "capture_end": rounded(window[1], 3),
                 "window_s": rounded(window_s), "devices": len(devices),
                 "unmapped_flows": len(unmapped), "orc_events": len(orc),
                 "tap_stats": stops[-1].get("stats") if stops else None,
                 "resync_events": sum(1 for e in tap_events if e.get("kind") == "resync"),
                 "drop_events": sum(1 for e in tap_events if e.get("kind") == "drop"),
                 "undecoded_frames": sum(1 for e in tap_events if e.get("kind") == "frame"),
                 "flow_map_sources": sorted({m["source"] for m in flow_map.values()})},
        "devices": devices,
        "flows": flow_frame_stats(tap_events, _ip_hints(tap_events, flow_map)),
        "device_samples": _device_samples(device_events or []),
    }


def _device_samples(events: list[dict]) -> dict:
    by_dev: dict[str, tuple[list[dict], list[dict]]] = {}
    for e in events:
        dev = e.get("dev")
        if dev is None:
            continue
        samples, errors = by_dev.setdefault(dev, ([], []))
        if e.get("kind") == "devsample":
            samples.append(e)
        elif e.get("kind") == "devprobe_error":
            errors.append(e)
    return {dev: device_metrics(samples, errors) for dev, (samples, errors) in sorted(by_dev.items()) if samples}


def _ip_hints(tap_events: list[dict], flow_map: dict) -> dict[str, str]:
    """peer ip -> device for flows the mapper (register / ORC join) identified."""
    ips = flow_ips(tap_events)
    return {ips[f]: m["dev"] for f, m in flow_map.items() if f in ips}
