"""Save slicing, CSV/report/zip contents, name safety, and the UI endpoints for series/saves."""
import csv
import json
import threading
import urllib.error
import urllib.request
import zipfile

import pytest

from specmon import constants as C
from specmon.analyze.series import SeriesBuilder
from specmon.cli import main
from specmon.config.sites import Site
from specmon.serve import save as S
from specmon.store.jsonl import HourlyJsonl
from specmon.store.tsdb import Tsdb
from specmon.ui.server import UiState, serve
from tests.test_series import timeline

T0 = 1_000_000
SITE = Site(name="office", box="b")  # log_utc_offset_hours 9


def populate(tmp_path):
    out = tmp_path / "out"
    writers = {s: HourlyJsonl(str(out), "office", s, SITE.log_utc_offset_hours) for s in C.SOURCES}
    db = Tsdb(str(out / "office" / "series.sqlite"))
    builder = SeriesBuilder(db.add, db.add_tts)
    for ev in sorted(timeline(), key=lambda e: e["t"]):
        src = "orc" if ev["kind"] == "orc" else "tap"
        writers[src].append(ev)
        builder.add(ev)
    writers["dev"].append({"t": T0 + 1, "kind": "devsample", "dev": "tabA"})
    writers["tap"].append({"t": T0 + 500, "kind": "text", "type": "ping", "flow": "f1", "dir": "up"})  # outside
    builder.flush_all()
    for w in writers.values():
        w.close()
    return str(out), db


def test_parse_time_epoch_and_local_string():
    assert S.parse_time("1000000", 9) == 1_000_000
    assert S.parse_time("1970-01-02T09:00", 9) == 86400  # 09:00 KST on day 2 == 00:00 UTC
    with pytest.raises(ValueError):
        S.parse_time("yesterday", 9)


def test_save_range_slices_raw_csv_report_and_zip(tmp_path):
    out, db = populate(tmp_path)
    saves = str(tmp_path / "saves")
    res = S.save_range(out, saves, SITE, db, T0, T0 + 30, "meeting 1/2")
    folder = tmp_path / "saves" / res["name"]
    assert res["name"].startswith("office-") and res["name"].endswith("-meeting_1_2") and "/" not in res["name"]
    tap = [json.loads(line) for line in (folder / "raw" / "tap.jsonl").read_text().splitlines()]
    assert tap and all(T0 <= e["t"] <= T0 + 30 for e in tap) and not any(e.get("type") == "ping" for e in tap)
    assert (folder / "raw" / "orc.jsonl").read_text() and (folder / "raw" / "ops.jsonl").read_text() == ""
    with open(folder / "series" / "tabA.csv", newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["state"] and {"cpu_total", "fps", "gap_max_ms"} <= set(rows[0]) and len(rows) >= 20
    assert any(r["state"] == C.STATE_TTS_PLAYING for r in rows)
    doc = json.loads((folder / "report.json").read_text())
    assert doc["range"]["label"] == "meeting 1/2" and "tabA" in doc["states"] and "tabA" in doc["live_spec"]
    assert "상태별 부하" in (folder / "report.md").read_text()
    with zipfile.ZipFile(tmp_path / "saves" / res["zip"]) as zf:
        names = set(zf.namelist())
    assert {res["name"] + "/report.md", res["name"] + "/raw/tap.jsonl", res["name"] + "/series/tabA.csv"} <= names
    with pytest.raises(FileExistsError):
        S.save_range(out, saves, SITE, db, T0, T0 + 30, "meeting 1/2")
    with pytest.raises(ValueError):
        S.save_range(out, saves, SITE, db, T0 + 30, T0, "bad")
    assert [x["file"] for x in S.list_saves(saves, "office")] == [res["zip"]] and S.list_saves(saves, "field") == []
    db.close()


def test_safe_zip_path_blocks_traversal(tmp_path):
    (tmp_path / "a.zip").write_bytes(b"PK")
    assert S.safe_zip_path(str(tmp_path), "a.zip") is not None
    for bad in ("../a.zip", "a/b.zip", "a.txt", "%2e%2e%2fa.zip", ""):
        assert S.safe_zip_path(str(tmp_path), bad) is None


def test_cli_save_creates_folder_and_zip(tmp_path):
    out, db = populate(tmp_path)
    db.close()
    cfg = tmp_path / "sites.toml"
    cfg.write_text('[sites.office]\nbox = "b"\n')
    rc = main(["save", "--site", "office", "--from", str(T0), "--to", str(T0 + 30), "--label", "cli",
               "--config", str(cfg), "--out-dir", out, "--saves-dir", str(tmp_path / "saves")])
    assert rc == 0 and len(list((tmp_path / "saves").glob("*.zip"))) == 1
    assert main(["save", "--site", "office", "--from", "5", "--to", "1", "--config", str(cfg), "--out-dir", out,
                 "--saves-dir", str(tmp_path / "saves")]) == 2


class DbCollector:
    """Real queries/saves over a populated store, no collection threads."""

    def __init__(self, out, db, saves_dir):
        self.site, self.out, self.db, self.saves_dir, self.started = SITE, out, db, saves_dir, False

    def status(self):
        return {"box": "b", "running": self.started, "message": "ok", "error": None}

    def discover(self):
        return []

    def devices(self):
        return [{"key": "tabA", "label": "tabA"}]

    def snapshot(self, key):
        return {}

    def start(self):
        self.started = True

    def stop(self):
        self.started = False

    def series(self, key, t0, t1):
        from specmon.serve import queries
        return queries.series_payload(self.db, key, t0, t1)

    def states(self, key, t0, t1):
        from specmon.serve import queries
        return queries.states_payload(self.db, key, t0, t1)

    def spec(self, key, t0, t1):
        from specmon.serve import queries
        return queries.spec_payload(self.db, key, t0, t1)

    def save(self, t0, t1, label):
        return S.save_range(self.out, self.saves_dir, self.site, self.db, t0, t1, label)

    def saves(self):
        return S.list_saves(self.saves_dir, "office")


def http(url, method="GET", body=None, headers=None):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(), exc.headers


def test_ui_series_states_spec_save_and_download(tmp_path):
    out, db = populate(tmp_path)
    saves = str(tmp_path / "saves")
    changes = []
    state = UiState(["office"], lambda n: DbCollector(out, db, saves), default="office", saves_dir=saves,
                    on_change=lambda s: changes.append(s.running_sites()))
    srv = serve(state, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    try:
        q = "?site=office&device=tabA&from=%d&to=%d" % (T0, T0 + 30)
        ser = json.loads(http(base + "/api/series" + q)[1])
        assert ser["res"] == 1 and len(ser["t"]) == len(ser["cols"]["state"]) >= 20
        assert ser["tts"][0]["wire_bytes"] == 90_000
        st = json.loads(http(base + "/api/states" + q)[1])
        assert C.STATE_TTS_PLAYING in st["states"] and "delta_vs_idle" in st
        spec = json.loads(http(base + "/api/spec" + q)[1])
        names = [r["name"] for r in spec["rows"]]
        assert "업링크 raw 비트레이트" in names and any("송신 버퍼" in n for n in names)
        assert next(r for r in spec["rows"] if r["name"] == "업링크 raw 비트레이트")["value"] == 256.0
        assert http(base + "/api/series?site=office&device=tabA&from=x")[0] == 400
        code, _, _ = http(base + "/api/save?site=office", "POST", b"{}")
        assert code == 403  # needs the X-Specmon header
        hdr = {"X-Specmon": "1"}
        code, body, _ = http(base + "/api/save?site=office", "POST",
                             json.dumps({"from": str(T0), "to": str(T0 + 30), "label": "ui"}).encode(), hdr)
        assert code == 200, body
        name = json.loads(body)["name"]
        listing = json.loads(http(base + "/api/saves?site=office")[1])
        assert listing[0]["name"] == name
        code, data, headers = http(base + "/saves/" + listing[0]["file"])
        assert code == 200 and data[:2] == b"PK" and "attachment" in headers["Content-Disposition"]
        assert http(base + "/saves/..%2Fout%2Fx.zip")[0] == 404
        assert http(base + "/api/save?site=office", "POST", b'{"from": "nope", "to": "1"}', hdr)[0] == 400
        http(base + "/api/start?site=office", "POST", b"", hdr)
        assert changes[-1] == ["office"]  # start/stop persist the running set (state.json)
    finally:
        srv.shutdown()
        srv.server_close()
        db.close()


def test_overview_overlay_and_summary(tmp_path):
    import time as _t

    from specmon.serve import queries
    out, db = populate(tmp_path)
    devs = [{"key": "tabA", "label": "room / tabA (speaker)", "debug": True}, {"key": "ghost", "label": "ghost"}]
    ov = queries.overview_payload(db, devs, {"tabA": {"state": "정상", "retries": 0}}, T0, T0 + 30, T0 + 40)
    row = ov["rows"][0]
    assert row["key"] == "tabA" and row["tts"]["wire_bytes"] == 90_000 and row["fps"] is not None
    assert ov["rows"][1]["state"] is None  # no data: shown as an empty row, not an error
    assert ov["summary"]["devices"] == 2 and ov["summary"]["max_concurrent_playing"] == 1
    assert ov["summary"]["max_concurrent_at"] is not None
    lay = queries.overlay_payload(db, devs, T0, T0 + 30)
    assert [d["key"] for d in lay["devices"]] == ["tabA", "ghost"] and lay["devices"][1]["t"] == []
    assert _t.time() > 0
    db.close()


def test_overview_online_counts_flow_rows_by_frames_and_physical_devices_once(tmp_path):
    from specmon.serve import queries
    db = Tsdb(str(tmp_path / "s.sqlite"))

    def put(key, state, fps):
        db.add([{"t": T0 + s, "dev": key, "state": state, "fps": fps, "wire_kbps": 150.0 if fps else 0.0,
                        "uplink_active": 1 if fps else 0, "gap_max_ms": 100.0, "seq_lost": 0} for s in range(30)])

    put("192.0.2.4", C.STATE_IDLE, 10)  # flow row with frames
    put("192.0.2.1", C.STATE_IDLE, 0)  # flow row, no recent frames
    put("tabA", C.STATE_IDLE, 10)  # device id row; its ip is the same physical device
    put("192.0.2.13", C.STATE_IDLE, 10)  # flow row aliased to tabA by discovery
    devs = [{"key": k, "label": k, "ip": i, "dev": d} for k, i, d in (
        ("192.0.2.4", "192.0.2.4", None), ("192.0.2.1", "192.0.2.1", None), ("tabA", "192.0.2.13", "tabA"),
        ("192.0.2.13", "192.0.2.13", None))]
    ov = queries.overview_payload(db, devs, {}, T0, T0 + 30, T0 + 31)
    assert [r["online"] for r in ov["rows"]] == [True, False, True, True]
    assert ov["summary"]["online"] == 2  # 192.0.2.4 + tabA (== 192.0.2.13)
    db.close()
