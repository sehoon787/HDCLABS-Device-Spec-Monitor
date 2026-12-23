"""Hourly JSONL, SQLite downsampling, disk cap, per-state aggregation, frame-event stats."""
import json
import os
from pathlib import Path

from specmon import constants as C
from specmon.analyze.frames import flow_frame_stats
from specmon.analyze.states import concurrent_peak, state_table
from specmon.store.disk_guard import enforce_cap
from specmon.store.jsonl import HourlyJsonl, mask_ipv4, read_range
from specmon.store.tsdb import Tsdb, downsample, pick_resolution

T0 = 1_000_000_000  # 2001-09-09 01:46:40 UTC


def row(t, state=C.STATE_IDLE, **kw):
    base = {"t": t, "dev": "d", "state": state, "playing": 0, "fps": 10, "wire_kbps": 100.0, "uplink_active": 1,
            "rx_fps": 0, "rx_kbps": 0.0, "gap_max_ms": 110.0, "seq_lost": 0, "wake": 0, "rms_dbfs": -40.0,
            "cpu_total": 10.0, "cpu_app": 5.0, "thr_audio": 1.0, "thr_ws": 2.0, "thr_media": 0.0, "thr_other": 0.5,
            "pss_kb": 100_000, "net_rx_kbps": 1.0, "net_tx_kbps": 100.0}
    return {**base, **kw}


def test_hourly_rotation_mask_and_range_read(tmp_path):
    w = HourlyJsonl(str(tmp_path), "office", "orc", utc_offset_hours=9, mask=True)
    w.append({"t": T0, "line": "peer 192.0.2.14 up"})
    w.append({"t": T0 + 3600, "line": "later"})
    w.close()
    files = sorted(p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.jsonl"))
    assert files == ["office/20010909/orc-10.jsonl", "office/20010909/orc-11.jsonl"]  # KST hours
    text = (tmp_path / files[0]).read_text()
    assert "192.0.2.14" not in text and "*.*.*.*" in text
    assert mask_ipv4("a 192.0.2.19:80 b") == "a *.*.*.*:80 b"
    got = list(read_range(str(tmp_path), "office", "orc", T0 - 10, T0 + 10, 9))
    assert [r["t"] for r in got] == [T0]
    assert len(list(read_range(str(tmp_path), "office", "orc", T0 - 10, T0 + 4000, 9))) == 2


def test_downsample_aggregation_rules():
    rows = [row(T0 + i, C.STATE_IDLE, cpu_total=float(i), gap_max_ms=float(i), seq_lost=1) for i in range(10)]
    rows[3]["state"] = C.STATE_TTS_PLAYING
    rows[4]["state"] = C.STATE_DISCONNECTED
    out = downsample(rows, 10)
    assert len(out) == 1 and out[0]["t"] == T0 // 10 * 10
    assert out[0]["state"] == C.STATE_DISCONNECTED  # highest priority in the bucket
    assert out[0]["cpu_total"] == 4.5 and out[0]["gap_max_ms"] == 9.0 and out[0]["seq_lost"] == 10
    assert pick_resolution(600) == 1 and pick_resolution(6 * 3600) == 60 and pick_resolution(3 * 3600) == 10


def test_tsdb_writes_three_resolutions_and_picks_by_span(tmp_path):
    db = Tsdb(str(tmp_path / "s.sqlite"))
    start = T0 // 60 * 60
    db.add([row(start + i) for i in range(200)])
    db.add([row(start + 200 + i) for i in range(10)])  # closes the earlier 10 s / 60 s buckets
    res, rows = db.query("d", start, start + 209)
    assert res == 1 and len(rows) == 210
    res10, rows10 = db.query("d", start, start + 209, res=10)
    assert len(rows10) >= 19 and rows10[0]["t"] == start
    res60, rows60 = db.query("d", start, start + 209, max_points=2)  # span 209 s / 2 points -> must coarsen
    assert res60 == 60 and rows60 and rows60[0]["cpu_total"] == 10.0
    db.add_tts("d", {"t": start + 5, "wire_bytes": 10, "decoded_bytes": 8, "duration_ms": 100.0, "sample_rate": 16000})
    assert db.tts("d", start, start + 10)[0]["wire_bytes"] == 10
    assert db.devices() == ["d"]
    db.close()


def test_disk_cap_deletes_oldest_but_keeps_newest_per_source(tmp_path):
    site = tmp_path / "office"
    for day, hour, mtime in (("20260101", "00", 100), ("20260101", "01", 200), ("20260102", "02", 300),
                             ("20260102", "03", 400)):
        d = site / day
        d.mkdir(parents=True, exist_ok=True)
        p = d / ("tap-%s.jsonl" % hour)
        p.write_text("x" * 1000)
        os.utime(p, (mtime, mtime))
    (site / "series.sqlite").write_text("keep")
    status = enforce_cap(str(site), cap_bytes=2500)
    left = sorted(p.name for p in site.rglob("*.jsonl"))
    assert left == ["tap-02.jsonl", "tap-03.jsonl"] and status.deleted_files == 2  # oldest-first
    assert enforce_cap(str(site), cap_bytes=100).deleted_files == 1  # the newest (still being written) is kept
    assert [p.name for p in site.rglob("*.jsonl")] == ["tap-03.jsonl"]
    assert (site / "series.sqlite").exists() and "상한" in status.warning
    assert not (site / "20260101").exists()  # emptied day folder removed
    assert enforce_cap(str(site), cap_bytes=10_000, deleted_before=2).warning  # the UI keeps warning after deletion


def test_disk_warning_near_cap(tmp_path):
    d = tmp_path / "s" / "20260101"
    d.mkdir(parents=True)
    (d / "tap-00.jsonl").write_text("x" * 950)
    assert "90%" in enforce_cap(str(tmp_path / "s"), cap_bytes=1000).warning


def test_state_table_percentiles_delta_and_concurrent_peak():
    rows = [row(T0 + i, C.STATE_IDLE, cpu_total=10.0 + (i % 3)) for i in range(30)]
    rows += [row(T0 + 100 + i, C.STATE_TTS_PLAYING, cpu_total=30.0 + i, cpu_app=20.0, pss_kb=150_000)
             for i in range(5)]
    rows += [row(T0 + 200, C.STATE_TTS_RX, cpu_total=80.0, uplink_active=0)]  # not streaming: not concurrent
    t = state_table(rows)
    idle, play = t["states"][C.STATE_IDLE], t["states"][C.STATE_TTS_PLAYING]
    assert idle["seconds"] == 30 and idle["cpu_total"]["p50"] == 11.0 and idle["cpu_total"]["max"] == 12.0
    assert play["cpu_total"]["p50"] == 32.0 and play["cpu_total"]["max"] == 34.0 and play["pss_kb"]["max"] == 150_000
    assert t["delta_vs_idle"][C.STATE_TTS_PLAYING]["cpu_total_p50"] == 21.0
    peak = t["concurrent_peak"]
    assert peak["cpu_total"] == 34.0 and peak["t"] == T0 + 104 and peak["seconds"] == 5
    assert concurrent_peak([row(T0)]) is None


def test_flow_frame_stats_from_undecoded_frames():
    ev = [{"t": T0, "kind": "flow_open", "flow": "f1", "peer": "192.0.2.4:5000"},
          {"t": T0, "kind": "text", "type": "ping", "flow": "f1", "dir": "up", "wire_bytes": 20}]
    t = T0
    for i in range(101):  # 10 fps, one 700 ms hole
        t += 0.7 if i == 50 else 0.1
        ev.append({"t": t, "kind": "frame", "flow": "f1", "dir": "up", "decoded": False, "wire_bytes": 1800,
                   "opcode": "binary"})
    ev.append({"t": T0 + 1, "kind": "frame", "flow": "f1", "dir": "down", "decoded": False, "wire_bytes": 2000,
               "opcode": "binary"})
    stats = flow_frame_stats(ev, {"192.0.2.4": "tabA"})
    up = next(s for s in stats if s["dir"] == "up")
    assert up["dev"] == "tabA" and up["peer_ip"] == "192.0.2.4" and up["frames"] == 101
    assert 9.0 < up["fps"] < 10.0 and up["interarrival_ms"]["max"] > 690 and up["gap_counts"][">500ms"] == 1
    assert up["interarrival_ms"]["p50"] == 100.0 and up["wire_kbps"] > 100
    assert any(s["dir"] == "down" for s in stats)  # per-direction entries; ping text is not a frame


def test_state_json_is_serialisable():
    json.dumps(state_table([row(T0)]))
    assert Path(__file__).exists()
