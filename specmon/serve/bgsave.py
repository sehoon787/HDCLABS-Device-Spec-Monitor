"""백그라운드 저장 작업 — 정식 저장·zip 만들기를 스레드에서 돌리고 진행률(바이트)을 상태로 노출한다.

담당: 작업 하나(동시에 하나만), 진행률·오류 상태, 끝날 때까지 기다리기(시험용).
담당하지 않음: 무엇을 저장할지(serve/save.py), 화면(ui). 스레드는 daemon 이라 종료를 막지 않는다 — 중간에 죽으면
  임시 폴더만 남고 다음 시작 때 checkpoint.recover 가 치운다.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Optional

RUNNING, DONE, ERROR = "running", "done", "error"


class SaveJob:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: Optional[dict] = None
        self._thread: Optional[threading.Thread] = None

    def start(self, kind: str, name: str, fn: Callable[[Callable[[int, int], None]], Any]) -> None:
        """Run `fn(progress)` in the background; `progress(done, total)` reports bytes."""
        with self._lock:
            if self._state and self._state["state"] == RUNNING:
                raise ValueError("이미 저장 중입니다: %s" % self._state["name"])
            self._state = {"kind": kind, "name": name, "state": RUNNING, "done": 0, "total": 0, "error": None}
            state = self._state
            self._thread = threading.Thread(target=self._run, args=(state, fn), daemon=True, name="save-" + kind)
        self._thread.start()

    def _run(self, state: dict, fn: Callable) -> None:
        def progress(done: int, total: int) -> None:
            state["done"], state["total"] = done, total

        try:
            fn(progress)
            state["state"] = DONE
        except Exception as exc:  # noqa: BLE001 - reported through status(); the partial folder was already removed
            state["error"] = "%s: %s" % (type(exc).__name__, exc)
            state["state"] = ERROR

    def status(self) -> Optional[dict]:
        with self._lock:
            s = self._state
            if s is None:
                return None
            pct = 100 if s["state"] == DONE else (int(100 * s["done"] / s["total"]) if s["total"] else 0)
            return {**s, "pct": min(pct, 99) if s["state"] == RUNNING else pct}

    def wait(self, timeout: float = 30.0) -> None:
        t = self._thread
        if t is not None:
            t.join(timeout)
