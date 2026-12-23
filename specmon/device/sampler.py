"""단말 샘플러 — shell 함수 하나로 명령을 돌려 JSONL 레코드를 만든다.

담당: 명령 목록, 폴백, 샘플 레코드 조립, probe-check 용 명령별 성공 여부.
담당하지 않음: adb/ssh 전송(adb_probe.py). 명령 하나가 실패해도 기록만 하고 계속한다.
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import Callable, Optional

from specmon import constants as C
from specmon.device import parsers as P

TOP_COMMANDS = ("top -b -n 1 -H -o PID,TID,%CPU,RES,NAME", "top -n 1")


class ProbeError(RuntimeError):
    """A device command failed, timed out, or printed nothing."""


@dataclass(frozen=True)
class CheckRow:
    name: str
    ok: bool
    detail: str


class Sampler:
    def __init__(self, shell: Callable[[str], str], package: str = "",
                 pss_every: int = C.PSS_EVERY_N_SAMPLES) -> None:
        self._shell = shell
        self.package = package
        self._pss_every = max(1, pss_every)
        self._n = 0
        self._last_pss: Optional[int] = None

    def _first(self, commands: tuple[str, ...], parse: Callable[[str], object]):
        last = "no output"
        for cmd in commands:
            try:
                value = parse(self._shell(cmd))
            except ProbeError as exc:
                last = str(exc)
                continue
            if value:
                return value
            last = "unparseable output of `%s`" % cmd
        raise ProbeError(last)

    def _app(self) -> Optional[tuple[int, str]]:
        hint = self.package or C.APP_PROCESS_HINT
        grep = "grep -F" if self.package else "grep -i"
        out = self._shell("ps -A | %s %s" % (grep, shlex.quote(hint)))
        return P.parse_ps_app(out, self.package or hint)

    def sample(self, now: float) -> tuple[dict, list[dict]]:
        rec: dict = {"t": round(now, 3), "kind": "devsample"}
        errors: list[dict] = []

        def grab(key: str, commands: tuple[str, ...], parse, store: Callable[[object], object]) -> None:
            try:
                rec[key] = store(self._first(commands, parse))
            except ProbeError as exc:
                errors.append({"t": rec["t"], "kind": "devprobe_error", "probe": key, "error": str(exc)[:160]})

        grab("stat", ("cat /proc/stat",), P.parse_proc_stat,
             lambda s: {"total": [s.total.busy, s.total.total], "cores": [[c.busy, c.total] for c in s.cores]})
        grab("load", ("cat /proc/loadavg",), P.parse_loadavg, list)
        grab("mem", ("cat /proc/meminfo",), P.parse_meminfo, dict)
        grab("threads", TOP_COMMANDS, P.parse_top,
             lambda rows: [{"pid": r.pid, "tid": r.tid, "cpu": r.cpu, "res_kb": r.res_kb, "name": r.name}
                           for r in rows])
        grab("freq_khz", ("cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq",), P.parse_ints, list)
        grab("temp_c", ("cat /sys/class/thermal/thermal_zone*/temp",), P.parse_thermal, list)
        grab("net", ("cat /proc/net/dev",), P.parse_net_dev, lambda d: {k: list(v) for k, v in d.items()})
        self._sample_app(rec, errors)
        self._n += 1
        return rec, errors

    def _sample_app(self, rec: dict, errors: list[dict]) -> None:
        try:
            app = self._app()
        except ProbeError:
            app = None
        if app is None:
            errors.append({"t": rec["t"], "kind": "devprobe_error", "probe": "app",
                           "error": "app process not found"})
            return
        pid, name = app
        if self._n % self._pss_every == 0:
            try:
                self._last_pss = P.parse_pss_kb(self._shell("dumpsys meminfo %s" % shlex.quote(name)))
            except ProbeError as exc:
                errors.append({"t": rec["t"], "kind": "devprobe_error", "probe": "pss", "error": str(exc)[:160]})
        rec["app"] = {"pkg": name, "pid": pid, "pss_kb": self._last_pss}

    def check(self) -> list[CheckRow]:
        """Run every command once; report which work (used by `probe-check`)."""
        rec, errors = self.sample(0.0)
        failed = {e["probe"]: e["error"] for e in errors}
        rows = []
        for key in ("stat", "load", "mem", "threads", "freq_khz", "temp_c", "net"):
            rows.append(CheckRow(key, key in rec, failed.get(key, "ok")))
        rows.append(CheckRow("app_process", "app" in rec, failed.get("app", "ok")))
        rows.append(CheckRow("app_pss", bool(rec.get("app", {}).get("pss_kb")), failed.get("pss", "no PSS value")))
        return rows
