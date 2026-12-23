"""분석 공용 통계 헬퍼와 JSONL 로더.

담당: 백분위 계산, JSONL 읽기.
담당하지 않음: 도메인 지표(uplink/tts/duty).
"""
from __future__ import annotations

import json
from typing import Iterable, Optional

import numpy as np


def read_jsonl(path: str) -> list[dict]:
    events = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except ValueError:
                continue  # truncated last line of a killed capture
    return events


def pct_label(q: float) -> str:
    return "p%g" % q


def percentiles(values: Iterable[float], qs: Iterable[float]) -> dict[str, Optional[float]]:
    arr = np.asarray(list(values), dtype=float)
    if arr.size == 0:
        return {pct_label(q): None for q in qs}
    return {pct_label(q): round(float(np.percentile(arr, q)), 3) for q in qs}


def rounded(value: Optional[float], digits: int = 3) -> Optional[float]:
    return None if value is None else round(float(value), digits)
