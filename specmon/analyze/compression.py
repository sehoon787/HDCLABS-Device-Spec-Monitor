"""WS permessage-deflate 측정 — 압축률과 협상 파라미터.

담당: flow_open.ext 수집, 업/다운 방향별 압축 후(wire)/압축 전 바이트 비, 해제 불가 프레임 수.
담당하지 않음: 메모리 산식(report/spec.py).
압축 전 크기: 업링크 오디오 = payload_bytes + 오디오 헤더 + WS 프레임 헤더, 텍스트/바이너리 = payload_bytes.
"""
from __future__ import annotations

from specmon import constants as C
from specmon.analyze.stats import rounded


def _ratio(wire: int, raw: int):
    return rounded(wire / raw, 4) if raw else None


def compression_metrics(events: list[dict]) -> dict:
    ext = next((e["ext"] for e in events if e.get("kind") == "flow_open" and e.get("ext")), None)
    sums = {"up": [0, 0, 0], "down": [0, 0, 0]}  # wire, raw, messages
    for e in events:
        if not e.get("deflate") or e.get("dir") not in sums or "payload_bytes" not in e:
            continue
        raw = e["payload_bytes"]
        if e.get("kind") == "audio":
            raw += C.UPLINK_AUDIO_HEADER_BYTES + C.WS_UNCOMPRESSED_FRAME_OVERHEAD
        s = sums[e["dir"]]
        s[0] += e["wire_bytes"]
        s[1] += raw
        s[2] += 1
    return {
        "ext": ext,
        "up": {"messages": sums["up"][2], "ratio_wire_over_raw": _ratio(*sums["up"][:2])},
        "down": {"messages": sums["down"][2], "ratio_wire_over_raw": _ratio(*sums["down"][:2])},
        "undecoded_frames": sum(1 for e in events if e.get("kind") == "frame" and e.get("decoded") is False),
    }
