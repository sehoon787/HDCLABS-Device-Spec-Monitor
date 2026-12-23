"""ORC 로그 팔로워 — `ssh <box> docker logs -f` 줄을 이벤트로 바꾼다.

담당: 재연결 시 중복 줄 제거, IPv4 마스킹(파싱 전), 줄 → 이벤트(collect/orc_logs.parse_line) 변환, 프로세스 구동.
담당하지 않음: 저장·시계열(pipeline), 재연결 정책(sources.SourceRunner).
"""
from __future__ import annotations

import subprocess
import threading
from collections import deque
from typing import Callable, Iterable, Iterator

from specmon.collect.orc_logs import parse_line
from specmon.config.sites import Site
from specmon.device.sources import Health
from specmon.device.sshrun import ssh_argv
from specmon.store.jsonl import mask_ipv4

DEDUPE_WINDOW = 400  # `--since 1s` after a reconnect may repeat the last lines


class LineDeduper:
    def __init__(self, size: int = DEDUPE_WINDOW) -> None:
        self._seen: deque = deque(maxlen=size)
        self._set: set = set()

    def fresh(self, line: str) -> bool:
        if line in self._set:
            return False
        if len(self._seen) == self._seen.maxlen:
            self._set.discard(self._seen[0])
        self._seen.append(line)
        self._set.add(line)
        return True


def parse_stream(lines: Iterable[str], utc_offset_hours: float, deduper: LineDeduper) -> Iterator[dict]:
    for raw in lines:
        line = mask_ipv4(raw.rstrip("\n"))
        if not deduper.fresh(line):
            continue
        event = parse_line(line, utc_offset_hours)
        if event is not None:
            yield event


def logs_command(site: Site) -> str:
    return "docker logs -f --since 1s %s 2>&1" % site.container


class OrcFollower:
    def __init__(self, site: Site, on_event: Callable[[dict], None], popen: Callable = subprocess.Popen) -> None:
        self.site, self._on, self._popen = site, on_event, popen
        self._dedupe = LineDeduper()

    def close(self) -> None:
        proc = getattr(self, "_proc", None)
        if proc is not None and proc.poll() is None:
            proc.terminate()

    def step(self, health: Health, stop: threading.Event) -> None:
        proc = self._popen(ssh_argv(self.site.box, logs_command(self.site)), stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True, errors="replace")
        self._proc = proc
        health.ok()
        try:
            for ev in parse_stream(proc.stdout, self.site.log_utc_offset_hours, self._dedupe):
                self._on(ev)
                health.ok()
                if stop.is_set():
                    return
        finally:
            if proc.poll() is None:
                proc.terminate()
