"""ssh 로컬 포워딩 터널 수명주기.

담당: `ssh -N -L <local>:<ip>:<debug_port> <box>` 시작/대기/정리, 빈 로컬 포트 선택.
담당하지 않음: 디버그 활성화(remote_debug.py), adb(adb_probe.py).
"""
from __future__ import annotations

import socket
import subprocess
import time
from typing import Callable

from specmon import constants as C
from specmon.device.remote_debug import IPV4_RE
from specmon.device.sshrun import SSH_OPTS, SshError


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


class Tunnel:
    def __init__(self, box: str, ip: str, debug_port: int, popen: Callable = subprocess.Popen,
                 port_fn: Callable[[], int] = free_port, probe: Callable[[int], bool] = listening) -> None:
        if not IPV4_RE.match(ip):
            raise SshError("invalid device ip")
        self.box, self.ip, self.debug_port = box, ip, debug_port
        self._popen, self._port_fn, self._probe = popen, port_fn, probe
        self.local_port = 0
        self._proc = None

    def argv(self) -> list[str]:
        return ["ssh", "-N", *SSH_OPTS, "-o", "ExitOnForwardFailure=yes",
                "-L", "%d:%s:%d" % (self.local_port, self.ip, self.debug_port), self.box]

    def start(self) -> int:
        self.local_port = self._port_fn()
        self._proc = self._popen(self.argv(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        end = time.monotonic() + C.TUNNEL_WAIT_S
        while time.monotonic() < end:
            if self._proc.poll() is not None:
                raise SshError("tunnel ssh exited early")
            if self._probe(self.local_port):
                return self.local_port
            time.sleep(0.2)
        self.stop()
        raise SshError("tunnel did not come up")

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None or proc.poll() is not None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()

    def __enter__(self) -> "Tunnel":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()
