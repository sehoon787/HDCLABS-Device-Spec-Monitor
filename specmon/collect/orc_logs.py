"""`docker logs` 텍스트 → JSONL 이벤트.

담당: ORC 로그 한 줄을 이벤트 dict 로 바꾼다(registered/unregistered/ws_closed/tts/
  playback_done/wake_indicator/capture_result/muted/dts_strip). 알 수 없는 줄은 건너뛴다.
담당하지 않음: 로그 수집(scripts/pull_logs.sh), 이벤트 조인·통계(analyze).
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Iterable, Iterator, Optional

from specmon.constants import LOG_UTC_OFFSET_HOURS

LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) (\w+) \[([^\]]+)\] (.*)$")
TAG_RE = re.compile(r"^\[([^\]]+)\]\s*(.*)$")
KV_RE = re.compile(r'(\w+)=("(?:[^"\\]|\\.)*"|\S+)')
GROUP_SEP = " | "
# (tag, first word) → event name; first word "" means the tag alone identifies the line.
EVENT_NAMES = {
    ("hub", "registered"): "registered",
    ("hub", "unregistered"): "unregistered",
    ("ws", "closed"): "ws_closed",
    ("tts", ""): "tts",
    ("hub", "playback_done"): "playback_done",
    ("wake_indicator", ""): "wake_indicator",
    ("capture result", ""): "capture_result",
    ("hub", "muted"): "muted",
    ("hub", "DTS"): "dts_strip",
}


def _convert(raw: str):
    if raw.startswith('"') and raw.endswith('"') and len(raw) >= 2:
        return json.loads(raw) if "\\" in raw else raw[1:-1]
    if raw == "-":
        return None
    for cast in (int, float):
        try:
            return cast(raw)
        except ValueError:
            continue
    return raw


def parse_fields(rest: str) -> dict:
    fields = {}
    for segment in rest.split(GROUP_SEP):
        for key, raw in KV_RE.findall(segment):
            fields[key] = _convert(raw)
    return fields


def to_epoch(stamp: str, utc_offset_hours: float) -> float:
    naive = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S,%f")
    aware = naive.replace(tzinfo=timezone(timedelta(hours=utc_offset_hours)))
    return aware.timestamp()


def parse_line(line: str, utc_offset_hours: float = LOG_UTC_OFFSET_HOURS) -> Optional[dict]:
    m = LINE_RE.match(line.rstrip("\n"))
    if not m:
        return None
    stamp, level, logger, message = m.groups()
    tag_m = TAG_RE.match(message)
    if not tag_m:
        return None
    tag, rest = tag_m.groups()
    first = rest.split(" ", 1)[0] if rest else ""
    name = EVENT_NAMES.get((tag, first))
    if name is not None:
        body = rest[len(first):]
    else:
        name = EVENT_NAMES.get((tag, ""))
        body = rest
    if name is None:
        return None
    event = {"kind": "orc", "ev": name, "t": round(to_epoch(stamp, utc_offset_hours), 3),
             "ts": stamp, "level": level, "logger": logger}
    event.update(parse_fields(body))
    return event


def parse_lines(lines: Iterable[str], utc_offset_hours: float = LOG_UTC_OFFSET_HOURS) -> Iterator[dict]:
    for line in lines:
        event = parse_line(line, utc_offset_hours)
        if event is not None:
            yield event
