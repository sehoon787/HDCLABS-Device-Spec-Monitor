"""Light atomic checkpoint, shutdown path, background final save, and partial-folder recovery."""
import json
import threading
import time

import pytest

from specmon import constants as C
from specmon.serve import checkpoint as K
from specmon.serve import save as S
from tests.test_recording import SITE, T0, Clock, add_rows, make

HOURS = 3
SPAN = HOURS * 3600


def session_col(tmp_path, devices=("tabA", "tabB")):
    """A collector with an open session of `HOURS` hours: series rows for each device and raw tap events."""
    clock = Clock(T0)
    col = make(tmp_path, clock)
    sess = col.recording.begin()
    for dev in devices:
        add_rows(col, T0, SPAN, dev=dev)
    for i in range(0, SPAN, 30):
        col.pipeline.ingest("tap", {"t": T0 + i, "kind": "text", "type": "ping", "flow": "f", "dir": "up"})
    col.pipeline.flush()
    clock.now = T0 + SPAN
    return col, sess, clock


def tree_bytes(folder):
    return sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())


def test_checkpoint_is_light_and_lists_raw_files(tmp_path):
    col, sess, _ = session_col(tmp_path)
    t = time.monotonic()
    col.autosave()
    assert time.monotonic() - t < 2.0
    folder = tmp_path / "saves" / S.autosave_name("office", sess["id"])
    assert not (folder / "raw").exists() and not (tmp_path / "saves" / (folder.name + ".zip")).exists()
    man = json.loads((folder / "manifest.json").read_text())
    assert man["site"] == "office" and man["session"] == sess["id"] and man["from"] == T0 and man["complete"]
    assert man["raw_files"] and man["bytes_total"] == sum(f["bytes"] for f in man["raw_files"]) > 0
    assert all((tmp_path / "out" / f["file"]).is_file() for f in man["raw_files"])  # points into out/, not a copy
    assert sorted(man["devices"]) == ["tabA", "tabB"]
    rows = (folder / "series" / "tabA.csv").read_text().splitlines()
    assert SPAN // C.CHECKPOINT_CSV_RES_S - 2 <= len(rows) - 1 <= SPAN // C.CHECKPOINT_CSV_RES_S + 2
    doc = json.loads((folder / "report.json").read_text())
    assert doc["checkpoint"] and doc["states"]["tabA"]["seconds"] >= SPAN - 2 * C.CHECKPOINT_STATS_RES_S
    assert (folder / "report.md").read_text() and tree_bytes(folder) < 5 * 1024 * 1024
    listed = [s for s in col.saves() if s["autosave"]]
    assert len(listed) == 1 and listed[0]["file"] is None and listed[0]["raw_bytes"] == man["bytes_total"]
    col.close()


def test_failure_mid_build_keeps_previous_checkpoint(tmp_path, monkeypatch):
    col, sess, clock = session_col(tmp_path)
    col.autosave()
    folder = tmp_path / "saves" / S.autosave_name("office", sess["id"])
    before = (folder / "manifest.json").read_text()
    real = K._write_csv

    def boom(*a, **k):
        real(*a, **k)
        raise OSError("disk full")

    monkeypatch.setattr(K, "_write_csv", boom)
    clock.now += 600
    col.autosave()
    assert "자동 저장 실패" in col.error
    assert (folder / "manifest.json").read_text() == before
    assert [p.name for p in (tmp_path / "saves").iterdir()] == [folder.name]  # no tmp leftovers
    monkeypatch.undo()
    col.close()


def test_crash_between_park_and_move_is_recovered(tmp_path):
    col, sess, _ = session_col(tmp_path)
    col.autosave()
    saves = tmp_path / "saves"
    folder = saves / S.autosave_name("office", sess["id"])
    folder.rename(saves / (folder.name + S.OLD_TAG + "999"))  # old parked, new never moved in
    (saves / (folder.name + S.TMP_TAG + "999")).mkdir()
    assert K.recover(str(saves), "office")
    assert (folder / "manifest.json").is_file() and sorted(p.name for p in saves.iterdir()) == [folder.name]
    col.close()


def test_shutdown_writes_only_the_light_checkpoint(tmp_path, monkeypatch):
    col, sess, _ = session_col(tmp_path)

    def no_copy(*a, **k):
        raise AssertionError("raw copy at shutdown")

    monkeypatch.setattr(S, "_write_raw", no_copy)
    monkeypatch.setattr(S, "save_range", no_copy)
    monkeypatch.setattr(S, "make_zip", no_copy)
    col.stop()
    assert col.error is None
    assert (tmp_path / "saves" / S.autosave_name("office", sess["id"]) / "manifest.json").is_file()
    col.pipeline.close()


def test_budget_skips_remaining_devices_but_keeps_manifest(tmp_path):
    col, sess, _ = session_col(tmp_path)
    ticks = iter([0.0] + [100.0] * 50)  # the deadline passes before the first device
    K.write_checkpoint(str(tmp_path / "out"), str(tmp_path / "saves"), SITE, col.pipeline.db, sess, T0 + SPAN,
                       budget_s=1.0, monotonic=lambda: next(ticks))
    man = json.loads((tmp_path / "saves" / S.autosave_name("office", sess["id"]) / "manifest.json").read_text())
    assert man["complete"] is False and man["raw_files"] and man["devices"] == []
    col.close()


def test_background_save_reports_progress_and_renames_on_complete(tmp_path, monkeypatch):
    col, sess, clock = session_col(tmp_path)
    col.autosave()
    saves = tmp_path / "saves"
    auto = saves / S.autosave_name("office", sess["id"])
    gate, halfway = threading.Event(), threading.Event()
    real = S._write_raw

    def slow(out_dir, site, t0, t1, dest, progress=None, total=0):
        progress(total // 2, total)
        halfway.set()
        assert gate.wait(10)
        return real(out_dir, site, t0, t1, dest, progress, total)

    monkeypatch.setattr(S, "_write_raw", slow)
    res = col.save_recording("")
    assert res["saving"] and res["recording"]["active"] and res["recording"]["started_at"] == T0 + SPAN
    assert halfway.wait(10)
    job = col.recording_status()["save"]
    assert job["state"] == "running" and job["total"] > 0 and job["pct"] == 50
    names = [p.name for p in saves.iterdir()]
    assert res["name"] not in names and any(S.TMP_TAG in n for n in names)  # still a tmp folder
    assert auto.is_dir()  # checkpoint stays until the bundle is complete
    with pytest.raises(ValueError):
        col.save(T0, T0 + 5, "again")  # one background save at a time
    gate.set()
    col.save_job.wait()
    done = col.recording_status()["save"]
    assert done["state"] == "done" and done["pct"] == 100
    assert (saves / res["name"] / "raw" / "tap.jsonl").is_file() and (saves / (res["name"] + ".zip")).is_file()
    assert not auto.exists() and not any(S.TMP_TAG in p.name for p in saves.iterdir())
    col.close()


def test_failed_background_save_leaves_no_folder_and_keeps_checkpoint(tmp_path, monkeypatch):
    col, sess, _ = session_col(tmp_path)
    col.autosave()
    saves = tmp_path / "saves"
    monkeypatch.setattr(S, "_write_csv", lambda *a, **k: (_ for _ in ()).throw(OSError("boom")))
    col.save_recording("x")
    col.save_job.wait()
    st = col.recording_status()["save"]
    assert st["state"] == "error" and "boom" in st["error"]
    assert [p.name for p in saves.iterdir()] == [S.autosave_name("office", sess["id"])]
    col.close()


def test_large_save_skips_zip_and_zip_can_be_made_later(tmp_path):
    col, sess, _ = session_col(tmp_path)
    saves = tmp_path / "saves"
    res = S.save_range(str(tmp_path / "out"), str(saves), SITE, col.pipeline.db, T0, T0 + 600, "big", zip_max_bytes=0)
    assert res["zip"] is None and not list(saves.glob("*.zip")) and (saves / res["name"] / "raw").is_dir()
    entry = [s for s in col.saves() if s["name"] == res["name"]][0]
    assert entry["file"] is None and entry["size_kb"] > 0 and not entry["autosave"]
    assert col.make_zip(res["name"])["saving"]
    col.save_job.wait()
    assert (saves / (res["name"] + ".zip")).is_file()
    assert [s for s in col.saves() if s["name"] == res["name"]][0]["file"] == res["name"] + ".zip"
    with pytest.raises(ValueError):
        col.make_zip("../etc")
    col.close()


def test_start_removes_partial_autosave_and_writes_a_fresh_checkpoint(tmp_path):
    clock = Clock(T0)
    first = make(tmp_path, clock)
    sid = first.recording.begin()["id"]
    add_rows(first, T0, 120)
    first.pipeline.flush()
    clock.now = T0 + 120
    first.pipeline.close()  # the earlier process died; nothing but recording.json and an empty heavy autosave remain
    folder = tmp_path / "saves" / S.autosave_name("office", sid)
    (folder / "raw").mkdir(parents=True)
    again = make(tmp_path, clock)
    again.recording.begin()
    again._recover_checkpoints()
    assert not (folder / "raw").exists() and (folder / "manifest.json").is_file()
    assert [s["autosave"] for s in again.saves()] == [True]
    again.close()
