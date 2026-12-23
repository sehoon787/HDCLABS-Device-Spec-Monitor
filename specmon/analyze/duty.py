"""재생 듀티·전이중 필요성·재연결.

담당: 재생 구간 합집합, 재생 중 마이크 스트리밍 비율, 재연결 수/원인/최장 끊김.
담당하지 않음: 개별 지표 분포(uplink.py, tts.py).
재생 구간 가정: end = playback_done 시각(없으면 send + wav 길이), start = end - wav 길이.
"""
from __future__ import annotations

from collections import Counter
from typing import Optional

from specmon import constants as C
from specmon.analyze.stats import rounded


def playback_intervals(joined: list[dict]) -> list[tuple[float, float]]:
    spans = []
    for j in joined:
        dur = (j["wav_duration_ms"] or 0.0) / 1000.0
        if dur <= 0:
            continue
        end = j["t"] + j["send_to_done_ms"] / 1000.0 if j["send_to_done_ms"] is not None else j["t"] + dur
        spans.append((end - dur, end))
    return merge(spans)


def merge(spans: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for s, e in sorted(spans):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def duty_metrics(spans: list[tuple[float, float]], frames: list[dict], window_s: Optional[float]) -> dict:
    total = sum(e - s for s, e in spans)
    in_play = 0
    for f in frames:
        if any(s <= f["t"] <= e for s, e in spans):
            in_play += 1
    mic_s = in_play * C.UPLINK_FRAME_MS / 1000.0
    return {
        "playback_s": rounded(total), "playback_count": len(spans),
        "playback_duty_pct": rounded(100.0 * total / window_s) if window_s else None,
        "mic_frames_during_playback": in_play,
        "mic_streaming_during_playback_frac": rounded(min(1.0, mic_s / total), 4) if total > 0 else None,
    }


def connection_metrics(dev: str, tap_events: list[dict], flow_map: dict[str, dict],
                       orc: list[dict], window: tuple[float, float]) -> dict:
    flows = [f for f, m in flow_map.items() if m["dev"] == dev]
    spans = []
    causes: Counter = Counter()
    for flow in flows:
        evs = [e for e in tap_events if e.get("flow") == flow]
        if not evs:
            continue
        spans.append((min(e["t"] for e in evs), max(e["t"] for e in evs)))
        close = next((e for e in evs if e["kind"] == "flow_close"), None)
        if close:
            causes[close.get("cause")] += 1
    spans.sort()
    gaps = [b[0] - a[1] for a, b in zip(spans, spans[1:])]
    orc_closed = Counter("%s/%s" % (e.get("cause"), e.get("code")) for e in orc
                         if e.get("ev") == "ws_closed" and e.get("dev") == dev
                         and window[0] <= e["t"] <= window[1])
    return {"flows": len(spans), "reconnects": max(0, len(spans) - 1),
            "tap_close_causes": dict(causes), "orc_close_causes": dict(orc_closed),
            "longest_disconnect_s": rounded(max(gaps)) if gaps else 0.0}
