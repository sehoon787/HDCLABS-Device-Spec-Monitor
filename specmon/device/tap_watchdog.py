"""탭 감시 판정 — ORC 컨테이너 교체·무이벤트를 알아채 탭 재시작 사유를 돌려준다.

담당: ORC 컨테이너 id/실행 여부 조회 명령 해석, 재시작 사유 판정(순수 함수), 재시작 최소 간격 판단.
담당하지 않음: 탭 프로세스 구동·정지(tap_stream), 스케줄링·이벤트 기록(collector). ORC 컨테이너는 읽기만 한다.
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import Optional

from specmon import constants as C
from specmon.config.sites import Site
from specmon.device.sshrun import SshError, SshRunner

ID_PREFIX_LEN = 12
REASON_REDEPLOY = "ORC 재배포 감지 → 탭 재시작"
REASON_STOPPED = "ORC 컨테이너 정지 → 탭 재시작"
REASON_SILENT = "무이벤트 감시"
EVENT_REDEPLOY = "orc_redeploy"
EVENT_RESTART = "tap_restart"


@dataclass(frozen=True)
class Restart:
    event: str
    reason: str


def inspect_command(site: Site) -> str:
    return "docker inspect -f '{{.Id}} {{.State.Running}}' %s" % shlex.quote(site.container)


def read_orc_state(runner: SshRunner, site: Site) -> Optional[tuple[str, bool]]:
    """(container id, running) or None when the box could not be asked (a failed poll never restarts the tap)."""
    try:
        res = runner.run(inspect_command(site), timeout=C.TAP_WATCH_SSH_TIMEOUT_S)
    except SshError:
        return None
    parts = res.out.decode("utf-8", "replace").split() if res.rc == 0 else []
    if len(parts) != 2 or parts[1] not in ("true", "false"):
        return None
    return parts[0], parts[1] == "true"


def ops_shows_live_device(ops_t: Optional[float], devices: list[dict], now: float) -> bool:
    if ops_t is None or now - ops_t > C.OPS_FRESH_S:
        return False
    for d in devices:
        seen = d.get("last_seen_ago_s")
        if isinstance(seen, (int, float)) and seen < C.OPS_LIVE_SEEN_S:
            return True
    return False


def restart_reason(state: Optional[tuple[str, bool]], tap_cid: str, last_event_t: float, ops_live: bool,
                   now: float) -> Optional[Restart]:
    if state is not None:
        cid, running = state
        if not running:
            return Restart(EVENT_REDEPLOY, REASON_STOPPED)
        if cid != tap_cid:
            return Restart(EVENT_REDEPLOY, REASON_REDEPLOY)
    if ops_live and now - last_event_t >= C.TAP_NO_EVENT_S:
        return Restart(EVENT_RESTART, REASON_SILENT)
    return None


def restart_allowed(now: float, last_restart_t: float) -> bool:
    return now - last_restart_t >= C.TAP_RESTART_MIN_INTERVAL_S
