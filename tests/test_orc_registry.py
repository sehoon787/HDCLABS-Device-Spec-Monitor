"""ORC device-DB identity: parser, per-ip pick, precedence, name tag, one row per physical device, speaker targeting."""
import json
import time

import pytest

from specmon import constants as C
from specmon.device import discover as D
from specmon.device import orc_registry as R
from specmon.device.identity import Ident, ManualEntry
from specmon.device.learned import LearnedStore
from specmon.device.sshrun import SshError
from specmon.serve import queries
from tests.test_remote_debug import make_collector

OLD_W, NEW_W, SPK_A, SPK_B, STUDIO = "tablet_old1", "tablet_9d3b", "tablet_0e29", "tablet_5d1b", "tablet_st00"


def row(dev, ip, dtype="speaker", room="meeting", enabled=1, updated=100.0, source="box_ws"):
    return [dev, source, dtype, room, "n-" + dev, json.dumps({"ip": ip}) if ip else "{}", enabled, updated]


DUMP = json.dumps([
    row(OLD_W, "192.0.2.4", "wallpad", "living", updated=10.0),
    row(NEW_W, "192.0.2.4", "wallpad", "living", updated=50.0),
    row("tablet_dead", "192.0.2.4", "wallpad", "living", updated=999.0),  # newest, but not online
    row(SPK_A, "192.0.2.1", "speaker", "meeting"),
    row(SPK_B, "192.0.2.7", "speaker", "executive", enabled=0),  # disabled: ignored
    row(STUDIO, "192.0.2.11", "speaker", "studio", updated=5.0),
    row("tablet_noip", None),
    ["short"],
])


def test_parse_and_resolve_prefers_online_then_newest_and_skips_disabled():
    rows = R.parse_rows(DUMP)
    assert len(rows) == 7 and rows[0]["ip"] == "192.0.2.4" and rows[6]["ip"] is None  # malformed tuple dropped
    online = R.resolve(rows, frozenset({OLD_W}))
    assert online["192.0.2.4"].dev == OLD_W  # online id beats a newer updated_at
    offline = R.resolve(rows)
    assert offline["192.0.2.4"].dev == "tablet_dead"  # nobody online: newest updated_at
    assert "192.0.2.7" not in offline and "tablet_noip" not in {i.dev for i in offline.values()}
    assert (offline["192.0.2.1"].device_type, offline["192.0.2.1"].room, offline["192.0.2.1"].source) == (
        "speaker", "meeting", "orc_db")


def test_parse_rejects_garbage_and_online_ids_follow_last_seen():
    with pytest.raises(SshError):
        R.parse_rows("not json")
    with pytest.raises(SshError):
        R.parse_rows('{"a": 1}')
    ops = [{"device_id": "a", "last_seen_ago_s": 1}, {"device_id": "b", "last_seen_ago_s": 500}, {"device_id": "c"}]
    assert R.online_ids(ops) == frozenset({"a", "c"})


def test_remote_script_is_read_only_and_never_prints_the_path():
    assert "mode=ro" in R.READ_DB_PY and "INSERT" not in R.READ_DB_PY.upper() and "print(os.environ" not in R.READ_DB_PY


def test_tag_and_label_format():
    assert D.device_tag("meeting", "speaker") == "회의실 스피커" and D.device_tag("lobby", "kiosk") == "lobby kiosk"
    assert D.device_tag(None, None) == ""
    p = D.LabeledPeer("192.0.2.1", SPK_A, "meeting", "speaker", "orc_db")
    assert D.device_labels([p]) == ["192.0.2.1  [회의실 스피커]"]
    assert "tablet_0e29" in D.device_tip(SPK_A, "orc_db") and "orc_db" in D.device_tip(SPK_A, "orc_db")


def test_precedence_manual_live_orc_db_stored_register_burst_correlation(tmp_path):
    orc = {"192.0.2.4": R.OrcIdent("from_db", "speaker", "meeting", None)}
    peers = [D.Peer("192.0.2.4", 1)]
    st = LearnedStore(str(tmp_path / "l.json"))
    st.learn("192.0.2.4", "stored_reg", "r", "speaker", "register", 100.0)
    burst, corr = {"192.0.2.4": Ident("burst", None, None)}, {"192.0.2.4": Ident("corr", None, None)}
    live = [{"kind": "flow_open", "flow": "f", "peer": "192.0.2.4:9"},
            {"kind": "text", "type": "register", "flow": "f", "device_id": "live", "room_id": "r"}]
    manual = {"192.0.2.4": ManualEntry("other", "manual_dev")}

    def who(**kw):
        p = D.label_peers(peers, kw.pop("events", []), [], **kw)[0]
        return p.dev, p.source
    assert who(manual=manual, events=live, orc_db=orc) == ("manual_dev", "manual")
    assert who(events=live, orc_db=orc, learned=st.active(100)) == ("live", "tap")
    assert who(orc_db=orc, learned=st.active(100), burst=burst, correlated=corr) == ("from_db", "orc_db")
    assert who(learned=st.active(100), burst=burst, correlated=corr) == ("stored_reg", "tap")
    assert who(burst=burst, correlated=corr) == ("burst", "tts_burst")
    assert who(correlated=corr) == ("corr", "correlation")
    assert who() == (None, "none")


def test_learned_orc_db_never_overrides_a_register_but_replaces_weaker(tmp_path):
    st = LearnedStore(str(tmp_path / "l.json"))
    st.learn("192.0.2.4", "burst", None, None, "tts_burst", 100.0)
    st.learn("192.0.2.4", "db", "meeting", "speaker", "orc_db", 200.0)
    assert st.active(200)["192.0.2.4"].dev == "db"
    st.learn("192.0.2.4", "reg", None, None, "register", 300.0)
    st.learn("192.0.2.4", "db2", None, None, "orc_db", 400.0)
    assert st.active(400)["192.0.2.4"].dev == "reg"


def test_collector_merges_ip_and_device_rows_into_one_and_targets_speakers(tmp_path):
    now = time.time()
    col = make_collector(tmp_path, lambda: "x")
    col._clock = lambda: now
    col._orc_rows = R.parse_rows(DUMP)
    col._ops = [{"device_id": NEW_W, "last_seen_ago_s": 1}, {"device_id": SPK_A, "last_seen_ago_s": 1}]
    peers = [D.Peer(ip, 1) for ip in ("192.0.2.4", "192.0.2.1", "192.0.2.11", "192.0.2.10")]
    col.pipeline.db.add([{"t": int(now) - 5 + s, "dev": k, "state": C.STATE_IDLE, "fps": 10, "wire_kbps": 100.0,
                          "uplink_active": 1, "gap_max_ms": 1.0, "seq_lost": 0}
                         for s in range(5) for k in ("192.0.2.4", NEW_W, SPK_A)])
    labeled = col._label(peers)
    by_ip = {p.ip: p for p in labeled}
    assert by_ip["192.0.2.4"].dev == NEW_W and by_ip["192.0.2.4"].source == "orc_db"
    assert by_ip["192.0.2.11"].device_type == "speaker" and by_ip["192.0.2.10"].source == "none"
    devices = col.devices()
    assert sorted(d["label"] for d in devices) == sorted([
        "192.0.2.10  [미식별]", "192.0.2.4  [거실 월패드]", "192.0.2.1  [회의실 스피커]", "192.0.2.11  [스튜디오 스피커]"])
    wall = next(d for d in devices if d["ip"] == "192.0.2.4")
    assert wall["key"] == NEW_W and NEW_W in wall["tip"] and "orc_db" in wall["tip"]
    assert len([d for d in devices if d["ip"] == "192.0.2.4"]) == 1  # the ip row and the id row are one device
    ov = queries.overview_payload(col.pipeline.db, devices, {}, int(now) - 10, int(now), now)
    assert ov["summary"]["online"] == 2 and ov["rows"][0]["tip"]
    # persisted with the orc_db tag, and remote debug targets: speakers yes, wallpad never
    assert col.pipeline.learned.active(now)["192.0.2.1"].source == "orc_db"
    col._request = object()
    started = []
    import specmon.device.collector as coll

    class W:
        def __init__(self, site, peer, *a):
            self.peer = peer

        def start(self):
            started.append(self.peer.ip)
    orig, coll.DeviceWorker = coll.DeviceWorker, W
    try:
        col._spawn_workers(labeled)
    finally:
        coll.DeviceWorker = orig
    assert sorted(started) == ["192.0.2.1", "192.0.2.11"]


def test_failed_read_keeps_last_good_rows(tmp_path):
    import threading
    col = make_collector(tmp_path, lambda: "x")
    col._orc_rows = R.parse_rows(DUMP)
    col.runner = type("R", (), {"check": lambda self, cmd, **kw: (_ for _ in ()).throw(SshError("boom"))})()
    health = type("H", (), {"last_error": None, "last_error_at": None, "ok": lambda self: None})()
    stop = threading.Event()
    stop.wait = lambda t=None: stop.set() or True
    col._orc_db_step(health, stop)
    assert len(col._orc_rows) == 7 and health.last_error == "boom"
