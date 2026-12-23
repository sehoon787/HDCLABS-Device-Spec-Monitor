"""저장 — 선택 구간의 원본 JSONL 조각, 시계열 CSV, 구간 리포트, zip 을 `saves/<이름>/` 에 만든다.

담당: 시각 파싱, 폴더·zip 생성, 저장 목록. 구간 분석은 기존 analyze/report 를 재사용하고 상태별 집계·실시간 스펙을 덧붙인다.
담당하지 않음: 수집(device), 화면. 저장물에는 IPv4 마스킹된 ORC 로그와 탭 이벤트(사내 피어 주소 포함)가 들어가므로
  외부 공유 전에 확인한다.
"""
from __future__ import annotations

import csv
import json
import os
import re
import shutil
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

from specmon import constants as C
from specmon.analyze.run import analyze
from specmon.analyze.states import state_table
from specmon.config.sites import Site
from specmon.report.live_spec import live_spec
from specmon.report.spec import build_report, render_markdown
from specmon.store.jsonl import hour_files, read_range
from specmon.store.tsdb import COLUMNS, Tsdb

SAFE_NAME = re.compile(r"[^0-9A-Za-z가-힣_.-]+")
ZIP_NAME_RE = re.compile(r"^[0-9A-Za-z가-힣_.-]+\.zip$")
STAMP = "%Y%m%dT%H%M%S"
TMP_TAG = ".tmp-"  # `<name>.tmp-<pid>`: a bundle or checkpoint still being built
OLD_TAG = ".old-"  # previous checkpoint parked during the swap
PROGRESS_STEP_BYTES = 256 * 1024
TIME_FORMATS = ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M")


def parse_time(text: str, utc_offset_hours: float) -> float:
    """Epoch seconds, or `YYYY-MM-DD[T ]HH:MM[:SS]` read in the site's local time."""
    try:
        return float(text)
    except ValueError:
        pass
    tz = timezone(timedelta(hours=utc_offset_hours))
    for fmt in TIME_FORMATS:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=tz).timestamp()
        except ValueError:
            continue
    raise ValueError("time must be epoch seconds or YYYY-MM-DDTHH:MM[:SS]: %r" % text)


def save_name(site: str, t0: float, t1: float, label: str, utc_offset_hours: float) -> str:
    tz = timezone(timedelta(hours=utc_offset_hours))
    parts = (SAFE_NAME.sub("_", site), datetime.fromtimestamp(t0, tz).strftime(STAMP),
             datetime.fromtimestamp(t1, tz).strftime(STAMP), SAFE_NAME.sub("_", label).strip("_"))
    return "-".join(p for p in parts if p)


def raw_file_list(out_dir: str, site: Site, t0: float, t1: float) -> list[dict]:
    """Hourly raw files under `out_dir` that overlap [t0, t1] (source, path relative to out_dir, size in bytes)."""
    root = Path(out_dir)
    return [{"source": src, "file": str(p.relative_to(root)), "bytes": p.stat().st_size}
            for src in C.SOURCES for p in hour_files(out_dir, site.name, src, t0, t1, site.log_utc_offset_hours)]


def _write_raw(out_dir: str, site: Site, t0: float, t1: float, dest: Path,
               progress: Optional[Callable[[int, int], None]] = None, total: int = 0) -> dict[str, list[dict]]:
    events: dict[str, list[dict]] = {}
    done, reported = 0, 0
    dest.mkdir(parents=True)
    for src in C.SOURCES:
        recs = sorted(read_range(out_dir, site.name, src, t0, t1, site.log_utc_offset_hours), key=lambda r: r["t"])
        events[src] = recs
        with open(dest / (src + ".jsonl"), "w", encoding="utf-8") as fh:
            for rec in recs:
                line = json.dumps(rec, ensure_ascii=False) + "\n"
                fh.write(line)
                done += len(line.encode("utf-8"))
                if progress and done - reported >= PROGRESS_STEP_BYTES:
                    reported = done
                    progress(min(done, total), total)
    return events


def _write_csv(db: Tsdb, t0: float, t1: float, dest: Path, res: int = 1) -> dict[str, list[dict]]:
    """One CSV per device (all series columns, `res` second rows)."""
    dest.mkdir(parents=True)
    rows_by_dev = {}
    for dev in db.devices():
        rows = db.query(dev, t0, t1, res=res)[1]
        if not rows:
            continue
        rows_by_dev[dev] = rows
        with open(dest / (re.sub(r"[^0-9A-Za-z_.-]", "_", dev) + ".csv"), "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(("t_epoch", *COLUMNS))
            for r in rows:
                w.writerow([r["t"], *(r[c] for c in COLUMNS)])
    return rows_by_dev


def _zip_dir(folder: Path, zip_path: Path) -> None:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(folder.rglob("*")):
            if p.is_file():
                zf.write(p, Path(folder.name) / p.relative_to(folder))


def make_zip(saves_dir: str, name: str) -> Path:
    """Zip a finished bundle folder; built beside the target and renamed so a half-written zip never shows up."""
    folder = Path(saves_dir) / name
    if not (folder / C.SAVE_META_FILE).is_file():
        raise ValueError("저장 폴더가 없습니다: %s" % name)
    zip_path = Path(saves_dir) / (name + ".zip")
    tmp = Path(saves_dir) / ("%s.zip%s%d" % (name, TMP_TAG, os.getpid()))
    try:
        _zip_dir(folder, tmp)
        os.replace(tmp, zip_path)
    finally:
        tmp.unlink(missing_ok=True)
    return zip_path


def _states_md(states: dict) -> str:
    lines = ["", "## 상태별 부하 (현 T527 실측, MCU 환산 아님)", ""]
    for dev, table in states.items():
        lines += ["### %s" % dev, "", "| 상태 | 초 | CPU p50 | CPU p95 | CPU max | 앱 CPU p50 | net 송신 p50 kbps |",
                  "|---|---|---|---|---|---|---|"]
        for s, st in table["states"].items():
            c, a = st["cpu_total"], st["cpu_app"]
            lines.append("| %s | %d | %s | %s | %s | %s | %s |" % (
                s, st["seconds"], c.get("p50"), c.get("p95"), c.get("max"), a.get("p50"), st["net_tx_kbps_p50"]))
        lines += ["", "동시 최대(TTS + 송신): %s" % table["concurrent_peak"], ""]
    return "\n".join(lines)


def autosave_name(site_name: str, session_id: str) -> str:
    return "%s-%s-%s" % (SAFE_NAME.sub("_", site_name), SAFE_NAME.sub("_", session_id), C.AUTOSAVE_SUFFIX)


def remove_save(saves_dir: str, name: str) -> None:
    """Delete a bundle folder and its zip (used to drop a session's autosave once the real save exists)."""
    shutil.rmtree(Path(saves_dir) / name, ignore_errors=True)
    (Path(saves_dir) / (name + ".zip")).unlink(missing_ok=True)


def check_save(saves_dir: str, site: Site, t0: float, t1: float, label: str) -> str:
    """Validate a final save request and return its bundle name (raises before any background work starts)."""
    if t1 <= t0:
        raise ValueError("--to must be later than --from")
    name = save_name(site.name, t0, t1, label, site.log_utc_offset_hours)
    if (Path(saves_dir) / name).exists():
        raise FileExistsError(name)
    return name


def _build_bundle(out_dir: str, site: Site, db: Tsdb, t0: float, t1: float, label: str, tmp: Path,
                  progress: Optional[Callable[[int, int], None]], total: int) -> list[str]:
    events = _write_raw(out_dir, site, t0, t1, tmp / "raw", progress, total)
    rows_by_dev = _write_csv(db, t0, t1, tmp / "series")
    analysis, report, note = {"meta": {"empty": True}, "devices": {}}, {}, ""
    try:
        if events["tap"]:
            analysis = analyze(events["tap"], events["orc"], site.log_utc_offset_hours, events["dev"])
        report = build_report(analysis)
    except Exception as exc:  # noqa: BLE001 - the raw data and CSV must be saved even if the report step fails
        note = "\n\n리포트 생성 실패(원본·CSV 는 저장됨): %s: %s\n" % (type(exc).__name__, exc)
        report = {"error": note.strip()}
    states = {d: state_table(r) for d, r in rows_by_dev.items()}
    live = {d: live_spec(r, db.tts(d, t0, t1)) for d, r in rows_by_dev.items()}
    doc = {"range": {"from": t0, "to": t1, "label": label}, "report": report, "states": states,
           "live_spec": live, "flows": analysis.get("flows")}
    (tmp / "report.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (tmp / "report.md").write_text((render_markdown(report) if not note else note) + _states_md(states), encoding="utf-8")
    meta = {"from": t0, "to": t1, "label": label, "autosave": False}
    (tmp / C.SAVE_META_FILE).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return sorted(rows_by_dev)


def save_range(out_dir: str, saves_dir: str, site: Site, db: Tsdb, t0: float, t1: float, label: str = "",
               progress: Optional[Callable[[int, int], None]] = None, zip_max_bytes: int = C.ZIP_MAX_BYTES) -> dict:
    """Final save. Built in `<name>.tmp-<pid>` and renamed when complete; the zip is skipped above `zip_max_bytes`
    of raw input (the folder holds the uncompressed raw slices; `make_zip` can build the zip later)."""
    name = check_save(saves_dir, site, t0, t1, label)
    folder = Path(saves_dir) / name
    tmp = Path(saves_dir) / (name + TMP_TAG + str(os.getpid()))
    total = sum(f["bytes"] for f in raw_file_list(out_dir, site, t0, t1))
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        devices = _build_bundle(out_dir, site, db, t0, t1, label, tmp, progress, total)
        tmp.rename(folder)  # complete bundles only ever appear under their real name
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    if progress:
        progress(total, total)
    zip_name = make_zip(saves_dir, name).name if total <= zip_max_bytes else None
    return {"name": name, "dir": str(folder), "zip": zip_name, "devices": devices}


def _folder_bytes(folder: Path) -> int:
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def _read_meta(folder: Path) -> dict:
    try:
        meta = json.loads((folder / C.SAVE_META_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    try:
        manifest = json.loads((folder / C.MANIFEST_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    return {"from": meta.get("from"), "to": meta.get("to"), "label": meta.get("label", ""),
            "autosave": bool(meta.get("autosave")), "raw_bytes": manifest.get("bytes_total")}


def list_saves(saves_dir: str, site_name: Optional[str] = None) -> list[dict]:
    """Bundles = folders with meta.json (final saves, checkpoints) plus loose zips; `file` is None without a zip."""
    root = Path(saves_dir)
    if not root.exists():
        return []
    names = {p.name for p in root.iterdir() if p.is_dir() and TMP_TAG not in p.name and OLD_TAG not in p.name
             and (p / C.SAVE_META_FILE).is_file()} | {z.stem for z in root.glob("*.zip")}
    out = []
    for name in sorted(names, reverse=True):
        if site_name is not None and not name.startswith(site_name + "-"):
            continue
        zip_path, folder = root / (name + ".zip"), root / name
        size = zip_path.stat().st_size if zip_path.is_file() else (_folder_bytes(folder) if folder.is_dir() else 0)
        out.append({"name": name, "file": zip_path.name if zip_path.is_file() else None,
                    "size_kb": round(size / 1024, 1), **_read_meta(folder)})
    return out


def safe_zip_path(saves_dir: str, file: str) -> Optional[Path]:
    if not ZIP_NAME_RE.match(file):
        return None
    path = Path(saves_dir) / file
    return path if path.is_file() else None
