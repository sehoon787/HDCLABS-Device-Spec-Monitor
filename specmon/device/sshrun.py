"""박스로 ssh 명령 실행 래퍼.

담당: `ssh <box> <cmd>` 실행, stdin 전달(요청 본문은 stdin 으로만), 타임아웃·오류 정리.
담당하지 않음: 명령 내용·응답 해석.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import Callable, Optional

from specmon import constants as C

SSH_OPTS = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=%d" % C.SSH_CONNECT_TIMEOUT_S)


class SshError(RuntimeError):
    pass


@dataclass(frozen=True)
class RunResult:
    rc: int
    out: bytes
    err: str


def ssh_argv(box: str, remote_cmd: str) -> list[str]:
    return ["ssh", *SSH_OPTS, box, remote_cmd]


class SshRunner:
    def __init__(self, box: str, run: Callable = subprocess.run) -> None:
        self.box = box
        self._run = run

    def run(self, remote_cmd: str, stdin: Optional[bytes] = None,
            timeout: float = C.SSH_DEFAULT_TIMEOUT_S) -> RunResult:
        try:
            proc = self._run(ssh_argv(self.box, remote_cmd), input=stdin, capture_output=True, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise SshError("ssh %s timed out after %ss" % (self.box, timeout)) from exc
        except OSError as exc:
            raise SshError("ssh unavailable: %s" % type(exc).__name__) from exc
        err = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        return RunResult(proc.returncode, proc.stdout, err[-1] if err else "")

    def check(self, remote_cmd: str, **kw) -> bytes:
        res = self.run(remote_cmd, **kw)
        if res.rc != 0:
            raise SshError("%s: rc=%d %s" % (self.box, res.rc, res.err[:200]))
        return res.out
