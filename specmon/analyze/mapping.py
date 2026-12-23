"""흐름(flow) → device_id 매핑.

담당: register 이벤트로 매핑하고, 못 찾은 흐름은 play_tts 문구를 ORC `[tts] dev= text=` 와 조인해 보강.
담당하지 않음: 지표 계산.
"""
from __future__ import annotations

from collections import Counter

from specmon.constants import TTS_JOIN_WINDOW_S


def map_flows(tap_events: list[dict], orc_events: list[dict]) -> dict[str, dict]:
    """flow → {"dev": str, "source": "register"|"tts_join", "device_type", "room_id", "firmware_version"}."""
    mapping: dict[str, dict] = {}
    for ev in tap_events:
        if ev.get("kind") == "text" and ev.get("type") == "register" and ev.get("device_id"):
            mapping[ev["flow"]] = {"dev": ev["device_id"], "source": "register",
                                   "device_type": ev.get("device_type"), "room_id": ev.get("room_id"),
                                   "firmware_version": ev.get("firmware_version")}
    orc_tts = [e for e in orc_events if e.get("ev") == "tts" and e.get("text") and e.get("dev")]
    votes: dict[str, Counter] = {}
    for ev in tap_events:
        if ev.get("kind") != "text" or ev.get("type") != "play_tts" or ev["flow"] in mapping:
            continue
        for log in orc_tts:
            if log["text"] == ev.get("text") and abs(log["t"] - ev["t"]) <= TTS_JOIN_WINDOW_S:
                votes.setdefault(ev["flow"], Counter())[log["dev"]] += 1
    for flow, counter in votes.items():
        mapping[flow] = {"dev": counter.most_common(1)[0][0], "source": "tts_join", "device_type": None,
                         "room_id": None, "firmware_version": None}
    return mapping
