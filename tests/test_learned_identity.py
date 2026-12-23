"""Durable ip <-> device identity: persistence, replay from stored JSONL, contradictions, TTL, overview count."""
import json
import time
from datetime import datetime, timedelta, timezone

from specmon import constants as C
from specmon.config.sites import Site
from specmon.device import discover as D
from specmon.device.identity import IdentityTracker
from specmon.device.learned import LearnedStore, replay
from specmon.device.pipeline import SitePipeline
from specmon.serve import queries
from tests.test_remote_debug import make_collector

DEVS = {"192.0.2.1": ("tablet_aaaa0000000001", "meeting"), "192.0.2.4": ("tablet_bbbb0000000002", "living"),
        "192.0.2.7": ("tablet_cccc0000000003", "executive")}
OFFSET = C.LOG_UTC_OFFSET_HOURS


def write_hour(root, site, source, t, events):
    local = datetime.fromtimestamp(t, timezone(timedelta(hours=OFFSET)))
    d = root / site / local.strftime("%Y%m%d")
    d.mkdir(parents=True, exist_ok=True)
    path = d / ("%s-%s.jsonl" % (source, local.strftime("%H")))
    with open(path, "a") as fh:
        for ev in events:
            fh.write(json.dumps(ev) + "\n")


def tap_events(t, devs=DEVS, midstream=False):
    out = []
    for i, (ip, (dev, room)) in enumerate(devs.items()):
        flow = "f-%d-%s" % (i, int(t))
        out += [{"t": t + i, "kind": "flow_open", "flow": flow, "peer": ip + ":5000", "midstream": midstream},
                {"t": t + i + 0.3, "kind": "text", "flow": flow, "type": "register", "device_id": dev,
                 "room_id": room, "device_type": "speaker"}]
    return out


def test_store_round_trip_and_atomic_file(tmp_path):
    path = str(tmp_path / "s" / "l.json")
    s = LearnedStore(path)
    s.learn("192.0.2.4", "dev1", "meeting", "speaker", "register", 100.0)
    s.learn("192.0.2.4", "dev1", None, None, "tts_burst", 200.0)  # same device: refresh, register stays
    s.save_if_dirty()
    e = LearnedStore(path).active(300.0)["192.0.2.4"]
    assert (e.dev, e.room, e.source, e.first_seen, e.last_seen, e.evidence_t) == ("dev1", "meeting", "register",
                                                                                100.0, 200.0, 100.0)
    (tmp_path / "s" / "l.json").write_text("{not json")
    assert LearnedStore(path).active(0) == {}  # corrupt file: start empty, no crash


def test_newer_register_replaces_and_lower_rank_does_not(tmp_path, caplog):
    s = LearnedStore(str(tmp_path / "l.json"))
    s.learn("192.0.2.4", "old", "r", "speaker", "register", 100.0)
    s.learn("192.0.2.4", "burst_dev", "r", "speaker", "tts_burst", 150.0)  # lower rank: ignored
    assert s.active(200)["192.0.2.4"].dev == "old"
    s.learn("192.0.2.4", "stale", "r", "speaker", "register", 50.0)  # older evidence: ignored
    assert s.active(200)["192.0.2.4"].dev == "old"
    with caplog.at_level("WARNING"):
        s.learn("192.0.2.4", "new", "r2", "speaker", "register", 160.0)  # DHCP change: register wins
    assert s.active(200)["192.0.2.4"].dev == "new" and "replaced" in caplog.text
    s.learn("192.0.2.4", "corr", "r", "speaker", "correlation", 170.0)
    assert s.active(200)["192.0.2.4"].dev == "new"


def test_ttl_applies_unless_ip_is_streaming(tmp_path):
    s = LearnedStore(str(tmp_path / "l.json"), ttl_s=100)
    s.learn("192.0.2.4", "dev1", None, None, "register", 1000.0)
    assert "192.0.2.4" in s.active(1100)
    assert s.active(1101) == {}
    assert "192.0.2.4" in s.active(1101, streaming=["192.0.2.4"])


def test_replay_from_day_dir_learns_registers_and_skips_midstream_and_outside_days(tmp_path):
    now = time.time()
    write_hour(tmp_path, "office", "tap", now - 600, tap_events(now - 600))
    write_hour(tmp_path, "office", "tap", now - 3 * 86400, tap_events(now - 3 * 86400, {"192.0.2.8": ("old", "x")}))
    write_hour(tmp_path, "office", "tap", now - 60, [{"t": now - 60, "kind": "flow_open", "flow": "f-mid",
                                                      "peer": "192.0.2.9:1", "midstream": True}])
    s, tr = LearnedStore(str(tmp_path / "l.json")), IdentityTracker()
    assert replay(s, tr, str(tmp_path), "office", now, OFFSET) == 3
    got = s.active(now)
    assert {ip: e.dev for ip, e in got.items()} == {ip: d for ip, (d, _) in DEVS.items()}
    assert got["192.0.2.4"].room == "living" and got["192.0.2.4"].source == "register"


def test_replay_is_bounded_by_bytes_newest_first(tmp_path):
    now = time.time()
    write_hour(tmp_path, "office", "tap", now - 7200, tap_events(now - 7200, {"192.0.2.4": ("older", "r")}))
    write_hour(tmp_path, "office", "tap", now - 600, tap_events(now - 600, {"192.0.2.6": ("newer", "r")}))
    newest = next(p for p in (tmp_path / "office").glob("*/tap-*.jsonl")
                  if "newer" in p.read_text())
    s = LearnedStore(str(tmp_path / "l.json"))
    replay(s, IdentityTracker(), str(tmp_path), "office", now, OFFSET, max_bytes=2 * newest.stat().st_size + 10)
    assert "192.0.2.6" in s.active(now)  # budget is split tap/orc, only the newest tap file fits
    assert "192.0.2.4" not in s.active(now)


def test_pipeline_persists_live_register_and_restores_after_restart(tmp_path):
    site = Site(name="office", box="b")
    p = SitePipeline(site, str(tmp_path))
    now = time.time()
    for ev in tap_events(now)[:2]:
        p.ingest("tap", ev)
    p.flush()
    p.close()
    saved = json.loads((tmp_path / "office" / C.LEARNED_FILE).read_text())["entries"]
    assert saved["192.0.2.1"]["dev"] == "tablet_aaaa0000000001" and saved["192.0.2.1"]["source"] == "register"
    p2 = SitePipeline(site, str(tmp_path))
    assert p2.learned.active(time.time())["192.0.2.1"].dev == "tablet_aaaa0000000001"
    p2.close()


def test_label_peers_uses_stored_register_but_live_register_and_manual_win(tmp_path):
    s = LearnedStore(str(tmp_path / "l.json"))
    s.learn("192.0.2.4", "stored", "r", "speaker", "register", 100.0)
    st = s.active(100)
    peers = [D.Peer("192.0.2.4", 1), D.Peer("192.0.2.10", 2)]
    out = D.label_peers(peers, [], [], learned=st)
    assert (out[0].dev, out[0].source) == ("stored", "tap")
    assert (out[1].dev, out[1].source) == (None, "none")  # unknown peer stays its own ip row, not guessed
    assert D.device_labels(out)[1] == "192.0.2.10  [미식별]"
    live = [{"kind": "flow_open", "flow": "f", "peer": "192.0.2.4:9"},
            {"kind": "text", "type": "register", "flow": "f", "device_id": "live", "room_id": "r"}]
    assert D.label_peers(peers[:1], live, [], learned=st)[0].dev == "live"


def test_overview_counts_physical_devices_after_replay(tmp_path):
    now = time.time()
    write_hour(tmp_path, "office", "tap", now - 600, tap_events(now - 600))
    col = make_collector(tmp_path, lambda: "x")
    col._clock = lambda: now
    pl = col.pipeline
    t0 = int(now) - 30
    for ip, (dev, _) in DEVS.items():  # after the alias the stream is keyed by device id; the ip rows are old history
        for key, streaming in ((dev, True), (ip, False)):
            pl.db.add([{"t": t0 + s, "dev": key, "state": C.STATE_IDLE if streaming else C.STATE_DISCONNECTED,
                        "fps": 10 if streaming else 0, "wire_kbps": 150.0 if streaming else 0.0,
                        "uplink_active": 1 if streaming else 0, "gap_max_ms": 100.0, "seq_lost": 0}
                       for s in range(30)])
    col._label([D.Peer(ip, 1) for ip in DEVS] + [D.Peer("192.0.2.10", 1)])
    devices = col.devices()
    assert sorted(d["key"] for d in devices) == sorted([d for d, _ in DEVS.values()] + ["192.0.2.10"])
    unknown = next(d for d in devices if d["key"] == "192.0.2.10")
    assert unknown["dev"] is None and unknown["source"] == "none" and unknown["label"] == "192.0.2.10  [미식별]"
    ov = queries.overview_payload(pl.db, devices, {}, t0, t0 + 30, now)
    assert ov["summary"]["devices"] == 4 and ov["summary"]["online"] == 3  # 3 physical devices; the unknown has no data
