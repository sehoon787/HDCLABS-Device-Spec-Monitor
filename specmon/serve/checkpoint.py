"""체크포인트 — 열린 녹화 세션의 가벼운 자동 저장. 원본은 복사하지 않고 `out/` 의 파일 목록만 기록한다.

담당: `saves/<site>-<세션id>-autosave/` 에 manifest.json(원본 파일·크기), meta.json, report.json/md,
  기기별 다운샘플 CSV 를 임시 폴더에 만들고 이름 바꾸기로 교체(이전 것은 새 것이 완성된 뒤에만 지움),
  시작 때 깨진 잔해 정리.
담당하지 않음: 정식 저장(원본 조각 복사·zip: serve/save.py), 주기 구동(device/collector.py).
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Callable, Optional

from specmon import constants as C
from specmon.analyze.states import state_table
from specmon.config.sites import Site
from specmon.report.live_spec import live_spec
from specmon.serve.save import OLD_TAG, TMP_TAG, _states_md, _write_csv, autosave_name, raw_file_list, remove_save
from specmon.store.tsdb import Tsdb


def _scale_seconds(table: dict, factor: int) -> dict:
    """The state table counts one second per row; stats rows are `factor` seconds each."""
    table["seconds"] *= factor
    for st in table["states"].values():
        st["seconds"] *= factor
    return table


def _build(out_dir: str, site: Site, db: Tsdb, session: dict, t1: float, dest: Path,
           deadline: Optional[float], monotonic: Callable[[], float]) -> bool:
    """Fill `dest`; returns True when every device made it in before the deadline."""
    t0, label = session["started_at"], session.get("label", "")
    files = raw_file_list(out_dir, site, t0, t1)
    complete = True
    rows_by_dev: dict[str, list[dict]] = {}
    for dev in db.devices():
        if deadline is not None and monotonic() > deadline:
            complete = False
            break
        rows = db.query(dev, t0, t1, res=C.CHECKPOINT_STATS_RES_S)[1]
        if rows:
            rows_by_dev[dev] = rows
    series = _write_csv(db, t0, t1, dest / "series", res=C.CHECKPOINT_CSV_RES_S) if rows_by_dev else {}
    states = {d: _scale_seconds(state_table(r), C.CHECKPOINT_STATS_RES_S) for d, r in rows_by_dev.items()}
    live = {d: live_spec(r, db.tts(d, t0, t1)) for d, r in rows_by_dev.items()}
    note = "체크포인트: 구간 리포트·원본 조각은 정식 저장 때 만든다. 상태 집계는 %d 초 해상도 근사.\n" % (
        C.CHECKPOINT_STATS_RES_S)
    doc = {"range": {"from": t0, "to": t1, "label": label}, "checkpoint": True, "states": states, "live_spec": live}
    (dest / "report.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    (dest / "report.md").write_text(note + _states_md(states), encoding="utf-8")
    manifest = {"site": site.name, "session": session["id"], "from": t0, "to": t1, "label": label,
                "raw_root": "out/", "raw_files": files, "bytes_total": sum(f["bytes"] for f in files),
                "devices": sorted(series), "complete": complete}
    (dest / C.MANIFEST_FILE).write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    meta = {"from": t0, "to": t1, "label": label, "autosave": True}
    (dest / C.SAVE_META_FILE).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return complete


def write_checkpoint(out_dir: str, saves_dir: str, site: Site, db: Tsdb, session: dict, t1: float,
                     budget_s: Optional[float] = None, monotonic: Callable[[], float] = time.monotonic) -> Path:
    """Replace the session's checkpoint. Any failure leaves the previous checkpoint exactly as it was."""
    if t1 <= session["started_at"]:
        raise ValueError("checkpoint range is empty")
    root = Path(saves_dir)
    name = autosave_name(site.name, session["id"])
    pid = str(os.getpid())
    final, tmp, old = root / name, root / (name + TMP_TAG + pid), root / (name + OLD_TAG + pid)
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    try:
        _build(out_dir, site, db, session, t1, tmp, None if budget_s is None else monotonic() + budget_s, monotonic)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    shutil.rmtree(old, ignore_errors=True)
    if final.exists():
        final.rename(old)  # a directory cannot be renamed over a non-empty one, so park the old one first
    tmp.rename(final)
    shutil.rmtree(old, ignore_errors=True)
    (root / (name + ".zip")).unlink(missing_ok=True)  # zip of a pre-light-checkpoint autosave
    return final


def recover(saves_dir: str, site_name: str) -> list[str]:
    """Startup cleanup: drop unfinished builds, restore a parked checkpoint, delete checkpoint folders without a
    manifest (empty or partial, e.g. a heavy copy killed midway). Returns what was touched."""
    root = Path(saves_dir)
    if not root.is_dir():
        return []
    touched = []
    suffix = "-" + C.AUTOSAVE_SUFFIX
    for p in sorted(root.iterdir()):
        if not p.name.startswith(site_name + "-"):
            continue
        if TMP_TAG in p.name:
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
        elif OLD_TAG in p.name and p.is_dir():
            final = root / p.name.split(OLD_TAG)[0]
            if final.exists():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.rename(final)  # the swap died between "park old" and "move new in": the old one is complete
        elif p.is_dir() and p.name.endswith(suffix) and not (p / C.MANIFEST_FILE).is_file():
            remove_save(saves_dir, p.name)
        else:
            continue
        touched.append(p.name)
    return touched
