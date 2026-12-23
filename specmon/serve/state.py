"""재시작 복원용 상태 파일(out/state.json).

담당: 수집 중이던 사이트 이름 목록을 저장·복원한다.
담당하지 않음: 수집 자체. 파일이 없거나 깨졌으면 빈 목록(아무것도 자동 시작하지 않음)으로 본다.
"""
from __future__ import annotations

import json
from pathlib import Path


class StateFile:
    def __init__(self, path: str) -> None:
        self.path = Path(path)

    def load(self) -> list[str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        names = data.get("running") if isinstance(data, dict) else None
        return [n for n in names if isinstance(n, str)] if isinstance(names, list) else []

    def save(self, running: list[str]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"running": sorted(running)}), encoding="utf-8")
        tmp.replace(self.path)  # atomic: a crash never leaves a half-written file
