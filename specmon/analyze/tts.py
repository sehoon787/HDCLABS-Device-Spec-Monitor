"""박스→단말 TTS 다운링크 지표와 ORC 로그 조인.

담당: play_tts 메시지 크기·WAV 길이 분포, send→done 지연, 실제 재생시간, 시간당 건수.
담당하지 않음: 마이크 스트림(uplink.py), 동시성(duty.py).
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Optional

from specmon import constants as C
from specmon.analyze.stats import percentiles, rounded


def play_events(events: list[dict]) -> list[dict]:
    return sorted((e for e in events if e.get("kind") == "text" and e.get("type") == "play_tts"),
                  key=lambda e: e["t"])


def _first_after(items: list[dict], t: float, window: float) -> Optional[dict]:
    for item in items:
        if 0 <= item["t"] - t <= window:
            return item
    return None


def join_playbacks(plays: list[dict], tap_events: list[dict], orc: list[dict], dev: str) -> list[dict]:
    """Per play_tts: tap-side done (same flow) and ORC-side tts/done (same dev + text)."""
    done_up = sorted((e for e in tap_events if e.get("kind") == "text" and e.get("type") == "playback_done"
                      and e.get("dir") == "up"), key=lambda e: e["t"])
    orc_tts = [e for e in orc if e.get("ev") == "tts" and e.get("dev") == dev]
    orc_done = sorted((e for e in orc if e.get("ev") == "playback_done" and e.get("dev") == dev),
                      key=lambda e: e["t"])
    joined = []
    for p in plays:
        flow_done = _first_after([d for d in done_up if d["flow"] == p["flow"]], p["t"],
                                 C.DONE_JOIN_WINDOW_S)
        log = next((o for o in orc_tts if o.get("text") == p.get("text")
                    and abs(o["t"] - p["t"]) <= C.TTS_JOIN_WINDOW_S), None)
        log_done = _first_after(orc_done, log["t"], C.DONE_JOIN_WINDOW_S) if log else None
        wav = p.get("wav") or {}
        joined.append({
            "t": p["t"], "wire_bytes": p["wire_bytes"],
            "payload_bytes": p.get("payload_bytes"), "text_chars": len(p.get("text") or ""),
            "sample_rate": wav.get("sample_rate"), "channels": wav.get("channels"), "bits": wav.get("bits"),
            "wav_duration_ms": wav.get("duration_ms"), "wav_data_bytes": wav.get("data_bytes"),
            "send_to_done_ms": rounded((flow_done["t"] - p["t"]) * 1000) if flow_done else None,
            "orc_log_matched": log is not None,
            "orc_send_to_done_ms": rounded((log_done["t"] - log["t"]) * 1000) if log_done else None,
            "orc_remaining_ms": log_done.get("remaining_ms") if log_done else None,
        })
    return joined


def _per_hour(joined: list[dict], utc_offset_hours: float) -> dict[str, int]:
    tz = timezone(timedelta(hours=utc_offset_hours))
    counts = Counter(datetime.fromtimestamp(j["t"], tz).strftime("%Y-%m-%d %H:00") for j in joined)
    return dict(sorted(counts.items()))


def tts_metrics(joined: list[dict], max_down_text_bytes: int, utc_offset_hours: float) -> dict:
    if not joined:
        return {"count": 0, "max_down_text_bytes": max_down_text_bytes}
    dur = [j["wav_duration_ms"] for j in joined if j["wav_duration_ms"] is not None]
    lat = [j["send_to_done_ms"] for j in joined if j["send_to_done_ms"] is not None]
    over = [j["send_to_done_ms"] - j["wav_duration_ms"] for j in joined
            if j["send_to_done_ms"] is not None and j["wav_duration_ms"] is not None]
    formats = Counter((j["sample_rate"], j["channels"], j["bits"]) for j in joined)
    sizes = [j["wire_bytes"] for j in joined]
    return {
        "count": len(joined),
        "wire_bytes": {**percentiles(sizes, (50, 95)), "max": max(sizes)},
        "payload_bytes_max": max([j["payload_bytes"] for j in joined if j["payload_bytes"]], default=None),
        "wav_duration_ms": {**percentiles(dur, (50, 95)), "max": max(dur) if dur else None},
        "formats": [{"sample_rate": k[0], "channels": k[1], "bits": k[2], "count": n}
                    for k, n in formats.most_common()],
        "max_down_text_bytes": max(max_down_text_bytes, max(sizes)),
        "send_to_done_ms": {**percentiles(lat, (50, 95)), "n": len(lat)},
        "done_minus_wav_duration_ms": {**percentiles(over, (50, 95)), "n": len(over)},
        "orc_matched": sum(1 for j in joined if j["orc_log_matched"]),
        "per_hour": _per_hour(joined, utc_offset_hours),
    }
