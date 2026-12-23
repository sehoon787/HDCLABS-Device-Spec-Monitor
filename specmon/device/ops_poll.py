"""`/v1/ops/devices` 1 초 폴러 — 박스에서 도는 ssh 루프 하나가 줄 단위 JSON 을 흘려 준다.

담당: 줄 → `devices` 이벤트(맥 수신 시각) 변환, 프로세스 구동.
담당하지 않음: 상태 판정(analyze/series.py), 재연결(sources.SourceRunner).
"""
from __future__ import annotations

import json
import subprocess
import threading
import time
from typing import Callable, Iterable, Iterator, Optional

from specmon import constants as C
from specmon.config.sites import Site
from specmon.device.sources import Health
from specmon.device.sshrun import ssh_argv


def poll_command(site: Site) -> str:
    return ("while true; do curl -s -m 3 localhost:%d/v1/ops/devices | tr -d '\\n'; echo; sleep %d; done"
            % (site.orc_port, C.OPS_POLL_INTERVAL_S))


def parse_ops_lines(lines: Iterable[str], clock: Callable[[], float] = time.time) -> Iterator[dict]:
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        try:
            devices = json.loads(raw)
        except ValueError:
            continue
        if isinstance(devices, list):
            yield {"t": round(clock(), 3), "kind": "devices", "devices": devices}


class OpsPoller:
    def __init__(self, site: Site, on_event: Callable[[dict], None], popen: Callable = subprocess.Popen,
                 clock: Callable[[], float] = time.time) -> None:
        self.site, self._on, self._popen, self._clock = site, on_event, popen, clock

    def close(self) -> None:
        proc = getattr(self, "_proc", None)
        if proc is not None and proc.poll() is None:
            proc.terminate()

    def step(self, health: Health, stop: threading.Event) -> Optional[None]:
        proc = self._popen(ssh_argv(self.site.box, poll_command(self.site)), stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, text=True, errors="replace")
        self._proc = proc
        try:
            for ev in parse_ops_lines(proc.stdout, self._clock):
                self._on(ev)
                health.ok()
                if stop.is_set():
                    return None
        finally:
            if proc.poll() is None:
                proc.terminate()
        return None
