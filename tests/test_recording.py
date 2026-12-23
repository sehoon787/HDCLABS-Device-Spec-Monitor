"""Recording lifecycle (start -> save -> next session, autosave overwrite, resume) and the endpoints over HTTP."""
import json
import threading
import urllib.error
import urllib.request

import pytest

from specmon import constants as C
from specmon.config.sites import Site
from specmon.device.collector import SiteCollector
from specmon.ui.server import UiState, serve

T0 = 1_000_000
SITE = Site(name="office", box="b")


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def make(tmp_path, clock):
    return SiteCollector(SITE, str(tmp_path / "out"), saves_dir=str(tmp_path / "saves"), clock=clock)


def add_rows(col, start, n, dev="tabA", cpu=30.0):
    col.pipeline.db.add([{"t": start + i, "dev": dev, "state": C.STATE_IDLE, "cpu_total": cpu, "fps": 10.0,
                          "wire_kbps": 150.0, "uplink_active": 1, "gap_max_ms": 100.0} for i in range(n)])


def test_start_save_opens_next_session_and_drops_autosave(tmp_path):
    clock = Clock(T0)
    col = make(tmp_path, clock)
    first = col.recording.begin()
    assert first["active"] and not first["resumed"] and first["started_at"] == T0
    add_rows(col, T0, 30)
    col.pipeline.ingest("tap", {"t": T0 + 1, "kind": "text", "type": "ping", "flow": "f", "dir": "up"})
    clock.now = T0 + 30
    col.autosave()
    auto = tmp_path / "saves" / ("office-%s-autosave" % first["id"])
    assert auto.is_dir() and (auto / "manifest.json").is_file()
    assert col.recording.status()["size_bytes"] > 0  # bytes written since start (REC size)

    result = col.save_recording("")  # default label = session start time; runs in the background
    col.save_job.wait()
    result["zip"] = result["name"] + ".zip"
    assert result["name"].startswith("office-") and (tmp_path / "saves" / result["zip"]).exists()
    assert not auto.exists() and not (tmp_path / "saves" / (auto.name + ".zip")).exists()
    nxt = result["recording"]
    assert nxt["active"] and nxt["started_at"] == T0 + 30 and nxt["size_bytes"] == 0 and not nxt["resumed"]
    saved = [s for s in col.saves() if not s["autosave"]]
    assert saved[0]["from"] == T0 and saved[0]["to"] == T0 + 30 and saved[0]["label"]
    col.close()


def test_autosave_overwrites_the_same_folder_and_extends_range(tmp_path):
    clock = Clock(T0 + 20)
    col = make(tmp_path, clock)
    col.recording.begin()
    clock.now = T0 + 50
    add_rows(col, T0 + 20, 20)
    col.autosave()
    clock.now = T0 + 90
    add_rows(col, T0 + 40, 30)
    col.autosave()
    autos = [s for s in col.saves() if s["autosave"]]
    assert len(autos) == 1 and autos[0]["to"] == T0 + 90  # one folder, overwritten by the later checkpoint
    col.close()


def test_unfinished_session_is_resumed_after_restart(tmp_path):
    clock = Clock(T0)
    col = make(tmp_path, clock)
    sid = col.recording.begin()["id"]
    add_rows(col, T0, 10)
    col.autosave()
    col.close()
    clock.now = T0 + 500
    again = make(tmp_path, clock)
    status = again.recording.begin()
    assert status["resumed"] and status["id"] == sid and status["started_at"] == T0
    again.close()


def test_corrupt_recording_file_starts_a_fresh_session(tmp_path):
    col = make(tmp_path, Clock(T0))
    col.recording.path.write_text("{not json", encoding="utf-8")
    assert col.recording.begin()["resumed"] is False
    col.close()


def test_save_without_open_session_is_an_error(tmp_path):
    col = make(tmp_path, Clock(T0))
    with pytest.raises(ValueError):
        col.save_recording("x")
    col.close()


@pytest.fixture()
def http(tmp_path):
    clock = Clock(T0 + 60)
    cols = []

    def factory(name):
        cols.append(make(tmp_path, clock))
        return cols[-1]

    state = UiState(["office"], factory, default="office", saves_dir=str(tmp_path / "saves"))
    srv = serve(state, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield "http://127.0.0.1:%d" % srv.server_address[1], state.collector("office"), clock
    srv.shutdown()
    srv.server_close()
    cols[0].close()


def call(url, data=None):
    req = urllib.request.Request(url, headers={"X-Specmon": "1"} if data is not None else {}, data=data,
                                 method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_spec_tiers_endpoint_all_and_single_device(http):
    base, col, _ = http
    add_rows(col, T0, 60, "tabA", cpu=20.0)
    add_rows(col, T0, 60, "tabB", cpu=70.0)
    code, body = call(base + "/api/spec_tiers?site=office&device=all&from=%d&to=%d" % (T0, T0 + 60))
    assert code == 200 and body["devices"] == ["tabA", "tabB"] and body["device"] == "all"
    assert [g["name"] for g in body["groups"]][:3] == ["마이크", "스피커/DAC", "CPU"]
    rows = {r["key"]: r for g in body["groups"] for r in g["rows"]}
    assert rows["net_up"]["cells"]["min"]["basis"] == "실측"
    assert rows["cpu_mhz"]["cells"]["min"]["basis"] == "데이터 대기"
    assert rows["cpu_app"]["cells"]["min"]["basis"] == "데이터 대기"  # nobody reported app cpu
    one = call(base + "/api/spec_tiers?site=office&device=tabA&range=120")[1]
    assert one["devices"] == ["tabA"]
    assert call(base + "/api/spec_tiers?site=nope")[0] == 404


def test_recording_endpoints_start_save_next(http):
    base, col, clock = http
    assert call(base + "/api/recording?site=office")[1] == {"active": False}
    col.recording.begin()
    add_rows(col, T0, 30)
    st = call(base + "/api/recording?site=office")[1]
    assert st["active"] and st["started_at"] == T0 + 60
    clock.now = T0 + 120
    assert call(base + "/api/recording/save?site=office", data=b"{}")[0] == 200  # needs X-Specmon (sent)
    col.save_job.wait()
    assert call(base + "/api/recording?site=office")[1]["save"]["state"] == "done"
    saves = call(base + "/api/saves?site=office")[1]
    assert len(saves) == 1 and saves[0]["to"] == T0 + 120 and not saves[0]["autosave"]
    assert call(base + "/api/recording?site=office")[1]["started_at"] == T0 + 120
    req = urllib.request.Request(base + "/api/recording/save?site=office", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as err:
        urllib.request.urlopen(req, timeout=5)
    assert err.value.code == 403
