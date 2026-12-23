"""녹화 세션 — "수집 시작" 이 세션 하나를 열고, "저장" 이 그 세션을 닫아 번들로 만든 뒤 곧바로 다음 세션을 연다.

담당: `out/<site>/recording.json`(id·시작 시각·라벨·누적 바이트) 영속화, 재시작 시 미완료 세션 이어받기(resumed),
  세션 이후 기록된 바이트 수(원본 JSONL 쓰기 카운터 기준). 시계·바이트 카운터는 주입한다(시험용).
담당하지 않음: 번들 생성(serve/save.py), 체크포인트 주기 구동(device/collector.py). 파일이 깨졌으면 새 세션으로 시작한다.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from specmon import constants as C

ID_FORMAT = "%Y%m%dT%H%M%S"


class Recording:
    def __init__(self, site_dir: Path, bytes_fn: Callable[[], int], clock: Callable[[], float] = time.time) -> None:
        self.path = Path(site_dir) / C.RECORDING_FILE
        self._bytes_fn, self._clock = bytes_fn, clock
        self._lock = threading.Lock()
        self._session: Optional[dict] = None
        self._base = 0  # byte counter value when this process picked the session up

    def _load(self) -> Optional[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        ok = isinstance(data, dict) and isinstance(data.get("id"), str) and isinstance(data.get("started_at"), (int, float))
        return data if ok else None

    def _persist(self) -> None:
        assert self._session is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._session["bytes"] = self._size()
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._session, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)  # atomic: a crash never leaves half a file

    def _size(self) -> int:
        assert self._session is not None
        return int(self._session.get("bytes", 0)) + max(0, self._bytes_fn() - self._base)

    def _new(self) -> dict:
        now = self._clock()
        return {"id": datetime.fromtimestamp(now).strftime(ID_FORMAT), "started_at": now, "label": "", "bytes": 0,
                "resumed": False}

    def begin(self) -> dict:
        """Open a session; an unfinished one on disk is resumed (flagged `resumed`)."""
        with self._lock:
            if self._session is None:
                found = self._load()
                self._session = {**found, "resumed": True} if found else self._new()
                self._base = self._bytes_fn()
                self._persist()
            return self.status()

    def checkpoint(self) -> None:
        with self._lock:
            if self._session is not None:
                self._base, carried = self._bytes_fn(), self._size()
                self._session["bytes"] = carried
                self._persist()

    def current(self) -> Optional[dict]:
        with self._lock:
            return dict(self._session) if self._session else None

    def status(self) -> dict:
        s = self._session
        if s is None:
            return {"active": False}
        return {"active": True, "id": s["id"], "started_at": s["started_at"], "label": s.get("label", ""),
                "resumed": bool(s.get("resumed")), "size_bytes": self._size(),
                "elapsed_s": max(0.0, self._clock() - s["started_at"])}

    def restart(self) -> dict:
        """Close the open session and open the next one right away (called after its bundle was saved)."""
        with self._lock:
            self._session = self._new()
            self._base = self._bytes_fn()
            self._persist()
            return self.status()
