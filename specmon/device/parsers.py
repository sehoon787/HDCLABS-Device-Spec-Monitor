"""안드로이드 shell 출력 파서(/proc/stat, meminfo, top, 주파수, 온도, net/dev, dumpsys, ps).

담당: 텍스트 → 불변 dataclass/단순 값. 입력이 이상하면 빈 값을 돌려준다(예외로 루프를 죽이지 않는다).
담당하지 않음: 명령 실행(sampler.py), 통계(analyze/device.py).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from specmon import constants as C

MEMINFO_KEYS = ("MemTotal", "MemFree", "MemAvailable", "Buffers", "Cached", "SwapTotal", "SwapFree")
SIZE_UNITS = {"K": 1, "M": 1024, "G": 1024 * 1024, "T": 1024 ** 3}
TEMP_MILLI_THRESHOLD = 1000  # thermal values above this are milli-degrees


@dataclass(frozen=True)
class CpuTimes:
    busy: int
    total: int


@dataclass(frozen=True)
class CpuStat:
    total: CpuTimes
    cores: tuple[CpuTimes, ...]


@dataclass(frozen=True)
class ThreadRow:
    pid: int
    tid: int
    cpu: float  # top %CPU, 100 = one full core
    res_kb: int
    name: str


def _cpu_times(parts: list[str]) -> Optional[CpuTimes]:
    try:
        nums = [int(p) for p in parts[1:9]]
    except ValueError:
        return None
    if len(nums) < 4:
        return None
    total = sum(nums)
    idle = nums[3] + (nums[4] if len(nums) > 4 else 0)  # idle + iowait
    return CpuTimes(busy=total - idle, total=total)


def parse_proc_stat(text: str) -> Optional[CpuStat]:
    total, cores = None, []
    for line in text.splitlines():
        parts = line.split()
        if not parts or not parts[0].startswith("cpu"):
            continue
        times = _cpu_times(parts)
        if times is None:
            continue
        if parts[0] == "cpu":
            total = times
        else:
            cores.append(times)
    return CpuStat(total, tuple(cores)) if total else None


def cpu_percent(prev: CpuTimes, cur: CpuTimes) -> Optional[float]:
    dt = cur.total - prev.total
    if dt <= 0:
        return None
    return round(100.0 * (cur.busy - prev.busy) / dt, 2)


def parse_loadavg(text: str) -> Optional[tuple[float, float, float]]:
    parts = text.split()
    try:
        return float(parts[0]), float(parts[1]), float(parts[2])
    except (IndexError, ValueError):
        return None


def parse_meminfo(text: str) -> dict[str, int]:
    out = {}
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        if key in MEMINFO_KEYS and rest.split():
            try:
                out[key] = int(rest.split()[0])
            except ValueError:
                continue
    return out


def parse_size_kb(token: str) -> int:
    m = re.fullmatch(r"([\d.]+)([KMGT]?)i?B?", token.strip(), re.I)
    if not m:
        return 0
    return int(float(m.group(1)) * SIZE_UNITS.get(m.group(2).upper() or "K", 1))


def _top_columns(header: list[str]) -> list[str]:
    cols = []
    for h in header:
        if h in ("S[%CPU]", "[%CPU]"):  # classic layout: state and cpu are two fields under one title
            cols += ["S", "%CPU"]
        else:
            cols.append(h)
    return cols


def parse_top(text: str) -> list[ThreadRow]:
    lines = text.splitlines()
    start = next((i for i, ln in enumerate(lines) if "PID" in ln.split() and "CPU" in ln.upper()), None)
    if start is None:
        return []
    cols = _top_columns(lines[start].split())
    idx = {c: i for i, c in enumerate(cols)}
    cpu_i = next((i for c, i in idx.items() if "CPU" in c.upper()), None)
    res_i = idx.get("RES")
    pid_i, tid_i = idx.get("PID"), idx.get("TID")
    if cpu_i is None or pid_i is None:
        return []
    rows = []
    for ln in lines[start + 1:]:
        parts = ln.split(None, len(cols) - 1)
        if len(parts) < len(cols):
            continue
        try:
            pid = int(parts[pid_i])
            tid = int(parts[tid_i]) if tid_i is not None else pid
            cpu = float(parts[cpu_i].rstrip("%"))
        except ValueError:
            continue
        res = parse_size_kb(parts[res_i]) if res_i is not None else 0
        rows.append(ThreadRow(pid, tid, cpu, res, parts[-1].strip()))
    return rows


def parse_ints(text: str) -> list[int]:
    return [int(t) for t in text.split() if re.fullmatch(r"-?\d+", t)]


def parse_thermal(text: str) -> list[float]:
    return [round(v / 1000.0, 1) if abs(v) >= TEMP_MILLI_THRESHOLD else float(v) for v in parse_ints(text)]


def parse_net_dev(text: str) -> dict[str, tuple[int, int]]:
    out = {}
    for line in text.splitlines():
        name, sep, rest = line.partition(":")
        name, nums = name.strip(), rest.split()
        if sep and name.startswith(C.NET_IFACE_PREFIXES) and len(nums) >= 9:
            out[name] = (int(nums[0]), int(nums[8]))
    return out


def parse_pss_kb(text: str) -> Optional[int]:
    m = re.search(r"TOTAL PSS:\s*(\d+)", text) or re.search(r"^\s*TOTAL\s+(\d+)", text, re.M)
    return int(m.group(1)) if m else None


def parse_ps_app(text: str, hint: str) -> Optional[tuple[int, str]]:
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and hint.lower() in parts[-1].lower() and parts[1].isdigit():
            return int(parts[1]), parts[-1]
    return None
