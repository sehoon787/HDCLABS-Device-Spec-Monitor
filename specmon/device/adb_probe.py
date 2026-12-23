"""adb 기반 단말 프로브(교체 가능한 DeviceProbe 프로토콜).

담당: `adb connect 127.0.0.1:<local>` 후 `adb shell` 로 Sampler 구동. 명령마다 타임아웃.
담당하지 않음: 터널·활성화. 디버그 포트 프로토콜이 adb 가 아니면 DeviceProbe 를 새로 구현해 꽂는다.
"""
from __future__ import annotations

import subprocess
from typing import Callable, Protocol

from specmon import constants as C
from specmon.device.sampler import ProbeError, Sampler


class DeviceProbe(Protocol):
    def connect(self, local_port: int) -> None: ...

    def sample(self, now: float) -> tuple[dict, list[dict]]: ...

    def check(self) -> list: ...

    def close(self) -> None: ...


class AdbProbe:
    def __init__(self, package: str = "", adb: str = "adb", run: Callable = subprocess.run,
                 timeout: float = C.ADB_CMD_TIMEOUT_S) -> None:
        self._adb, self._run, self._timeout = adb, run, timeout
        self._package = package
        self.serial = ""
        self._sampler: Sampler | None = None

    def _exec(self, args: list[str]) -> str:
        try:
            proc = self._run([self._adb, *args], capture_output=True, timeout=self._timeout)
        except subprocess.TimeoutExpired as exc:
            raise ProbeError("timeout after %ss" % self._timeout) from exc
        except OSError as exc:
            raise ProbeError("adb unavailable: %s" % type(exc).__name__) from exc
        out = proc.stdout.decode("utf-8", "replace")
        if proc.returncode != 0 or not out.strip():
            raise ProbeError("rc=%d %s" % (proc.returncode, proc.stderr.decode("utf-8", "replace")[:100].strip()))
        return out

    def shell(self, cmd: str) -> str:
        return self._exec(["-s", self.serial, "shell", cmd])

    def connect(self, local_port: int) -> None:
        self.serial = "127.0.0.1:%d" % local_port
        out = self._exec(["connect", self.serial])
        if "connected" not in out.lower():
            raise ProbeError("adb connect failed: %s" % out.strip()[:100])
        self._sampler = Sampler(self.shell, self._package)

    def sample(self, now: float) -> tuple[dict, list[dict]]:
        assert self._sampler is not None, "connect() first"
        return self._sampler.sample(now)

    def check(self) -> list:
        assert self._sampler is not None, "connect() first"
        return self._sampler.check()

    def close(self) -> None:
        if self.serial:
            try:
                self._exec(["disconnect", self.serial])
            except ProbeError:
                pass
