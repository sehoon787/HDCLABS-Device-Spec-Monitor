"""디스크 상한 — 원본 JSONL 이 상한을 넘으면 오래된 파일부터 지운다.

담당: 사용량 계산, 오래된 순 삭제, UI 경고 문구. 소스별로 가장 최근 파일(지금 쓰는 중)은 지우지 않는다.
담당하지 않음: 저장(jsonl), saves/ 폴더(사용자가 저장한 것은 지우지 않는다), SQLite 파일.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

GB = 1024 ** 3


@dataclass(frozen=True)
class DiskStatus:
    used_bytes: int
    cap_bytes: int
    deleted_files: int
    warning: str

    def to_dict(self) -> dict:
        return {"used_mb": round(self.used_bytes / 1024 ** 2, 1), "cap_mb": round(self.cap_bytes / 1024 ** 2, 1),
                "deleted_files": self.deleted_files, "warning": self.warning}


def _raw_files(site_dir: Path) -> list[Path]:
    return [p for p in site_dir.glob("*/*.jsonl") if p.parent.name.isdigit()]


def _newest_per_source(files: list[Path]) -> set[Path]:
    newest: dict[str, Path] = {}
    for p in files:
        src = p.name.rsplit("-", 1)[0]
        if src not in newest or p.stat().st_mtime > newest[src].stat().st_mtime:
            newest[src] = p
    return set(newest.values())


def enforce_cap(site_dir: str, cap_bytes: int, deleted_before: int = 0) -> DiskStatus:
    root = Path(site_dir)
    files = _raw_files(root) if root.exists() else []
    used = sum(p.stat().st_size for p in files)
    protected = _newest_per_source(files)
    deleted = 0
    for path in sorted(files, key=lambda p: p.stat().st_mtime):
        if used <= cap_bytes:
            break
        if path in protected:
            continue
        used -= path.stat().st_size
        path.unlink()
        deleted += 1
        if not any(path.parent.iterdir()):
            path.parent.rmdir()
    warning = ""
    if deleted or deleted_before:
        warning = "디스크 상한 %.1f GB 초과로 오래된 원본 %d개를 지웠다(시계열 DB는 유지)" % (
            cap_bytes / GB, deleted + deleted_before)
    elif used > cap_bytes * 0.9:
        warning = "원본 JSONL 이 상한의 90%% 를 넘었다(%.2f / %.1f GB)" % (used / GB, cap_bytes / GB)
    return DiskStatus(used, cap_bytes, deleted, warning)
