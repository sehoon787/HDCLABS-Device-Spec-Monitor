"""단말→박스 마이크 스트림 지표.

담당: 프레임률·비트레이트·도착 간격·seq 손실·시계 드리프트·레벨 통계·가동률.
담당하지 않음: TTS 다운링크(tts.py), 재생 중복(duty.py).
"""
from __future__ import annotations

from collections import Counter
from typing import Optional

import numpy as np

from specmon import constants as C
from specmon.analyze.stats import percentiles, rounded


def stream_frames(events: list[dict]) -> list[dict]:
    """Uplink streaming audio frames, time-ordered."""
    frames = [e for e in events if e.get("kind") == "audio" and e.get("dir") == "up"
              and e.get("msg_type") == C.MSG_STREAM]
    return sorted(frames, key=lambda e: e["t"])


def _by_flow(frames: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for f in frames:
        out.setdefault(f["flow"], []).append(f)
    return out


def _intervals_ms(frames: list[dict]) -> np.ndarray:
    chunks = [np.diff(np.array([f["t"] for f in fl])) * 1000.0 for fl in _by_flow(frames).values()
              if len(fl) > 1]
    return np.concatenate(chunks) if chunks else np.array([])


def _seq_loss(frames: list[dict]) -> dict:
    lost = resets = dups = 0
    for fl in _by_flow(frames).values():
        seq = np.array([f["seq"] for f in fl], dtype=np.int64)
        for d in np.diff(seq) & 0xFFFFFFFF:
            d = int(d)
            if d == 0:
                dups += 1
            elif d == 1:
                continue
            elif d <= C.SEQ_GAP_MAX:
                lost += d - 1
            else:
                resets += 1
    return {"lost_frames": lost, "duplicate_frames": dups, "seq_resets": resets}


def _drift(frames: list[dict]) -> dict:
    """Linear fit of device timestamp vs capture time on the longest flow."""
    best: Optional[list[dict]] = None
    for fl in _by_flow(frames).values():
        if best is None or len(fl) > len(best):
            best = fl
    if best is None or len(best) < C.DRIFT_MIN_FRAMES:
        return {"drift_ppm": None, "jitter_ms_std": None, "jitter_ms_p99_abs": None}
    t = np.array([f["t"] for f in best])
    dev = np.array([f["dev_ts_ms"] for f in best], dtype=float)
    if t[-1] - t[0] < C.DRIFT_MIN_SECONDS:
        return {"drift_ppm": None, "jitter_ms_std": None, "jitter_ms_p99_abs": None}
    slope, intercept = np.polyfit(t - t[0], dev - dev[0], 1)  # device ms per capture second
    resid = (dev - dev[0]) - (slope * (t - t[0]) + intercept)
    return {"drift_ppm": rounded((slope / 1000.0 - 1.0) * 1e6, 2),
            "jitter_ms_std": rounded(np.std(resid)),
            "jitter_ms_p99_abs": rounded(np.percentile(np.abs(resid), 99))}


def uplink_metrics(frames: list[dict], window_s: Optional[float]) -> dict:
    if not frames:
        return {"frames": 0}
    t = np.array([f["t"] for f in frames])
    span = float(t[-1] - t[0])
    payload = np.array([f["payload_bytes"] for f in frames])
    wire = np.array([f["wire_bytes"] for f in frames])
    iv = _intervals_ms(frames)
    sizes = Counter(int(w) for w in wire)
    streaming_s = float(iv[iv <= C.STREAM_GAP_MS].sum() / 1000.0) if iv.size else 0.0
    out = {
        "frames": len(frames), "span_s": rounded(span),
        "frames_per_s": rounded((len(frames) - 1) / span) if span > 0 else None,
        "payload_bytes_per_s": rounded(payload.sum() / span) if span > 0 else None,
        "wire_bytes_per_s": rounded(wire.sum() / span) if span > 0 else None,
        "wire_kbps": rounded(wire.sum() * 8 / 1000.0 / span) if span > 0 else None,
        "payload_kbps": rounded(payload.sum() * 8 / 1000.0 / span) if span > 0 else None,
        "frame_wire_bytes": {"p50": float(np.percentile(wire, 50)), "p95": float(np.percentile(wire, 95)),
                             "max": int(wire.max()), "distinct": dict(sizes.most_common(5))},
        "interarrival_ms": {**percentiles(iv, C.PERCENTILES),
                            "max": rounded(iv.max()) if iv.size else None},
        "gap_counts": {">%dms" % th: int((iv > th).sum()) for th in C.GAP_THRESHOLDS_MS},
        "streaming_s": rounded(streaming_s),
        "streaming_uptime_pct": rounded(100.0 * streaming_s / window_s) if window_s else None,
    }
    out.update(_seq_loss(frames))
    out.update(_drift(frames))
    return out


def mic_metrics(frames: list[dict]) -> dict:
    lv = [f for f in frames if "rms_dbfs" in f]
    if not lv:
        return {"frames": 0}
    rms = np.array([f["rms_dbfs"] for f in lv])
    peak = np.array([f["peak_dbfs"] for f in lv])
    active = rms[rms > C.DIGITAL_SILENCE_DBFS]
    samples = sum(f["payload_bytes"] // C.UPLINK_BYTES_PER_SAMPLE for f in lv)
    clips = sum(f.get("clip_count", 0) for f in lv)
    floor_src = active if active.size else rms
    p5 = float(np.percentile(floor_src, C.NOISE_FLOOR_PERCENTILE))
    p99_peak = float(np.percentile(peak, C.PEAK_PERCENTILE))
    dc = np.array([f.get("dc_offset", 0.0) for f in lv])
    return {
        "frames": len(lv),
        "rms_dbfs": percentiles(floor_src, C.RMS_PERCENTILES),
        "digital_silence_frac": rounded(float((rms <= C.DIGITAL_SILENCE_DBFS).mean()), 4),
        "peak_dbfs_max": rounded(peak.max()), "peak_dbfs_p99": rounded(p99_peak),
        "clip_rate": rounded(clips / samples, 12) if samples else None,
        "frames_with_clip_frac": rounded(float(np.mean([f.get("clip_count", 0) > 0 for f in lv])), 5),
        "dc_offset_mean": rounded(dc.mean(), 6), "dc_offset_abs_max": rounded(np.abs(dc).max(), 6),
        "dynamic_range_db": rounded(p99_peak - p5, 2),
    }
