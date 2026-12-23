"""수집 소스 공통 — 백오프, 건강 상태, 자동 재연결 러너.

담당: 지수 백오프(상한), 소스별 건강 보고(마지막 성공·마지막 오류·재시도 횟수), `step` 이 끝나거나 예외로 죽으면
  백오프 후 다시 부르는 스레드. 시계·대기 함수를 주입할 수 있어 가짜 시계로 시험한다.
담당하지 않음: 소스별 실제 연결(tap_stream/orc_follow/ops_poll/device_worker).
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from specmon import constants as C


class Backoff:
    def __init__(self, base_s: float = C.BACKOFF_BASE_S, cap_s: float = C.BACKOFF_CAP_S) -> None:
        self._base, self._cap = base_s, cap_s
        self._n = 0

    def next(self) -> float:
        delay = min(self._cap, self._base * (2 ** self._n))
        self._n += 1
        return delay

    def reset(self) -> None:
        self._n = 0


class Health:
    def __init__(self, name: str, clock: Callable[[], float] = time.time, expect_s: Optional[float] = None) -> None:
        self.name, self._clock, self.expect_s = name, clock, expect_s
        self.restarts = 0
        self.note: Optional[str] = None
        self.last_ok: Optional[float] = None
        self.last_error: Optional[str] = None
        self.last_error_at: Optional[float] = None
        self.retries = 0
        self.state = "대기"

    def ok(self) -> None:
        self.last_ok, self.state = self._clock(), "정상"

    def fail(self, message: str) -> None:
        self.last_error, self.last_error_at, self.state = message[:300], self._clock(), "재연결 중"
        self.retries += 1

    def restarted(self, reason: str) -> None:
        self.restarts += 1
        self.note = "%s (%s)" % (reason, time.strftime("%H:%M:%S", time.localtime(self._clock())))

    def to_dict(self) -> dict:
        out = {"name": self.name, "state": self.state, "last_ok": self.last_ok, "last_error": self.last_error,
               "last_error_at": self.last_error_at, "retries": self.retries}
        if self.expect_s is not None and self.last_ok is not None:
            stale = self._clock() - self.last_ok
            out["stale_s"] = round(stale, 1)
            if self.state == "정상" and stale > self.expect_s:  # healthy only while data keeps arriving
                out["state"] = "지연"
        if self.restarts:
            out["restarts"], out["note"] = self.restarts, self.note
        return out


class SourceRunner(threading.Thread):
    """Calls `step(health, stop_evt)` until stopped. `step` blocks while healthy and calls health.ok() on progress;
    returning or raising means "restart after backoff". A step that reported ok since the last attempt resets it."""

    def __init__(self, name: str, step: Callable[[Health, threading.Event], None],
                 clock: Callable[[], float] = time.time,
                 wait: Optional[Callable[[float], bool]] = None, backoff: Optional[Backoff] = None,
                 expect_s: Optional[float] = None) -> None:
        super().__init__(daemon=True, name=name)
        self.stop_evt = threading.Event()
        self.health = Health(name, clock, expect_s)
        self._step = step
        self._wait = wait or self.stop_evt.wait
        self._backoff = backoff or Backoff()

    def run(self) -> None:
        while not self.stop_evt.is_set():
            before = self.health.last_ok
            try:
                self._step(self.health, self.stop_evt)
                if not self.stop_evt.is_set():
                    self.health.fail("종료됨 — 재시작")
            except Exception as exc:  # noqa: BLE001 - every source must survive any failure and reconnect
                self.health.fail("%s: %s" % (type(exc).__name__, exc))
            if self.stop_evt.is_set():
                break
            if self.health.last_ok != before:
                self._backoff.reset()
            if self._wait(self._backoff.next()):
                break

    def stop(self) -> None:
        self.stop_evt.set()
        self.health.state = "중지"
