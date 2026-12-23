"""라이브 탭 이벤트 집계 — UI 용 최근 구간 업링크 통계.

담당: 스트리밍으로 들어오는 탭 이벤트를 기기별 롤링 윈도로 보관하고 analyze 의 지표 함수를 재사용해 계산.
담당하지 않음: 탭 프로세스 구동(tap_stream.py), 화면(ui).
"""
from __future__ import annotations

import threading
from collections import deque
from typing import Optional

from specmon import constants as C
from specmon.analyze.series import MAX_GAP_MS
from specmon.analyze.stats import percentiles, rounded
from specmon.analyze.uplink import mic_metrics, uplink_metrics

MAX_RECENT_TTS = 10
MAX_LABEL_EVENTS = 500


class TapLive:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._frames: dict[str, deque] = {}
        self._tts: dict[str, deque] = {}
        self._labels: deque = deque(maxlen=MAX_LABEL_EVENTS)
        self._last_t = 0.0

    def add(self, ev: dict, key: Optional[str] = None) -> None:
        """`key` = the series key of this event (device id, else ip) so panel and overview read the same flow."""
        kind, dev = ev.get("kind"), key or ev.get("dev")
        with self._lock:
            self._last_t = max(self._last_t, ev.get("t", 0.0))
            if kind == "flow_open" or (kind == "text" and ev.get("type") == "register"):
                self._labels.append(ev)
            if dev and ev.get("dir") == "up" and (kind == "audio" and ev.get("msg_type") == C.MSG_STREAM
                                                   or kind == "frame" and ev.get("opcode") == "binary"):
                self._frames.setdefault(dev, deque(maxlen=C.TAP_LIVE_MAX_FRAMES)).append(ev)
            elif kind == "text" and ev.get("type") == "play_tts" and dev:
                wav = ev.get("wav") or {}
                self._tts.setdefault(dev, deque(maxlen=MAX_RECENT_TTS)).append(
                    {"t": ev["t"], "wire_bytes": ev["wire_bytes"], "wav_duration_ms": wav.get("duration_ms"),
                     "sample_rate": wav.get("sample_rate")})

    def label_events(self) -> list[dict]:
        with self._lock:
            return list(self._labels)

    def devices(self) -> list[str]:
        with self._lock:
            return sorted(self._frames)

    def stats(self, *keys: str) -> dict:
        """First key with frames wins (the same device may be keyed by ip before its id was learned)."""
        for dev in keys:
            result = self._stats(dev)
            if result["uplink"].get("frames"):
                return result
        return self._stats(keys[0]) if keys else {}

    def _stats(self, dev: str) -> dict:
        with self._lock:
            frames = [f for f in self._frames.get(dev, ()) if f["t"] >= self._last_t - C.TAP_LIVE_WINDOW_S]
            tts = list(self._tts.get(dev, ()))
        decoded = [f for f in frames if f.get("kind") == "audio"]
        if decoded:  # same frames the overview counts; mid-stream (undecoded) flows only have wire stats
            up, mic = uplink_metrics(decoded, None), mic_metrics(decoded)
        else:
            up, mic = _wire_only_metrics(frames), {"frames": 0}
        return {"uplink": up, "mic": mic, "recent_tts": tts}


def _wire_only_metrics(frames: list[dict]) -> dict:
    """fps / wire kbps / gap percentiles for flows whose audio header was never seen (tap joined mid-stream)."""
    if not frames:
        return {"frames": 0}
    t = [f["t"] for f in frames]
    span = t[-1] - t[0]
    gaps = [(b - a) * 1000.0 for a, b in zip(t, t[1:]) if 0 < b - a <= MAX_GAP_MS]
    wire = sum(f.get("wire_bytes", 0) for f in frames)
    return {"frames": len(frames), "span_s": rounded(span),
            "frames_per_s": rounded((len(frames) - 1) / span) if span > 0 else None,
            "wire_kbps": rounded(wire * 8 / 1000.0 / span) if span > 0 else None,
            "interarrival_ms": percentiles(gaps, C.PERCENTILES), "lost_frames": None}
