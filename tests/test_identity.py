import json
import time
from types import SimpleNamespace

from specmon.device import discover as D
from specmon.device.identity import Ident, IdentityTracker, ManualEntry, ManualIdentity
from specmon.device.remote_debug import get_keychain_mdat
from tests.test_remote_debug import SECRET, RecordingRun, make_collector

T = 1_000.0
OPEN_A = {"t": T, "kind": "flow_open", "flow": "f-a", "peer": "192.0.2.1:5000"}
REG_A = {"t": T + 0.5, "kind": "text", "type": "register", "flow": "f-a", "device_id": "tablet_reg",
         "room_id": "meeting", "device_type": "speaker"}
PEERS = [D.Peer("192.0.2.1", 5000)]
CORR = {"192.0.2.1": Ident("tablet_corr", "living", "wallpad")}
MANUAL = {"192.0.2.1": ManualEntry("other", "tablet_man")}


def test_merge_precedence_manual_over_register_over_correlation():
    events = [OPEN_A, REG_A]
    assert D.label_peers(PEERS, events, [], CORR, MANUAL)[0] == D.LabeledPeer(
        "192.0.2.1", "tablet_man", None, "other", "manual")
    assert D.label_peers(PEERS, events, [], CORR, {})[0] == D.LabeledPeer(
        "192.0.2.1", "tablet_reg", "meeting", "speaker", "tap")
    assert D.label_peers(PEERS, [OPEN_A], [], CORR, {})[0] == D.LabeledPeer(
        "192.0.2.1", "tablet_corr", "living", "wallpad", "correlation")
    assert D.label_peers(PEERS, [OPEN_A], [], {}, {})[0].source == "none"


def test_manual_without_device_id_keeps_ip_key_but_sets_type_and_label():
    p = D.label_peers(PEERS, [], [], {}, {"192.0.2.1": ManualEntry("wallpad")})[0]
    assert (p.dev, p.device_type, p.source) == (None, "wallpad", "manual")
    assert D.device_labels([p]) == ["192.0.2.1  [월패드]"]
    full = D.LabeledPeer("192.0.2.1", "tablet_5d1b0000000099", "executive", "speaker", "tap")
    assert D.device_labels([full]) == ["192.0.2.1  [임원실 스피커]"]


def orc(t, ev, dev, **kw):
    return {"t": t, "kind": "orc", "ev": ev, "dev": dev, **kw}


def test_correlation_window_and_ambiguity():
    tr = IdentityTracker(window_s=2.0)
    tr.add_tap(OPEN_A)
    tr.add_orc(orc(T + 1.9, "registered", "tablet_x", room="meeting", type="speaker"))
    assert tr.correlated() == {"192.0.2.1": Ident("tablet_x", "meeting", "speaker")}
    late = IdentityTracker(window_s=2.0)
    late.add_tap(OPEN_A)
    late.add_orc(orc(T + 2.5, "registered", "tablet_x", room="r", type="speaker"))
    assert late.correlated() == {}
    two_devs = IdentityTracker()
    two_devs.add_tap(OPEN_A)
    for d in ("tablet_x", "tablet_y"):
        two_devs.add_orc(orc(T + 0.5, "registered", d, room="r", type="speaker"))
    assert two_devs.correlated() == {}  # two devices registered at once: not guessed
    two_ips = IdentityTracker()
    two_ips.add_tap(OPEN_A)
    two_ips.add_tap({"t": T + 0.2, "kind": "flow_open", "flow": "f-b", "peer": "192.0.2.4:6000"})
    two_ips.add_orc(orc(T + 0.5, "registered", "tablet_x", room="r", type="speaker"))
    assert two_ips.correlated() == {}  # two ips connected at once: not guessed


def test_correlation_uses_close_events_and_ignores_midstream_and_tap_stop():
    tr = IdentityTracker()
    tr.add_tap({**OPEN_A, "midstream": True})  # tap start time, not a connect time
    tr.add_orc(orc(T, "registered", "tablet_x", room="r", type="speaker"))
    assert tr.correlated() == {}
    tr.add_tap({"t": T + 50, "kind": "flow_close", "flow": "f-a", "cause": "fin"})
    tr.add_orc(orc(T + 51, "ws_closed", "tablet_x"))
    assert tr.correlated()["192.0.2.1"].dev == "tablet_x"
    stop = IdentityTracker()
    stop.add_tap(OPEN_A)
    stop.add_tap({"t": T + 50, "kind": "flow_close", "flow": "f-a", "cause": "tap_stop"})
    stop.add_orc(orc(T + 50, "ws_closed", "tablet_x"))
    assert stop.correlated() == {}


def test_manual_identity_persists_validates_and_overrides_toml(tmp_path):
    path = str(tmp_path / "s" / "identity.json")
    toml = {"192.0.2.1": {"device_id": "tablet_t", "role": "speaker"}, "bad ip": {"role": "speaker"},
            "192.0.2.5": {"role": "nonsense"}}
    m = ManualIdentity(toml, path)
    assert m.entries() == {"192.0.2.1": ManualEntry("speaker", "tablet_t")}
    m.set("192.0.2.1", "wallpad", "")
    m.set("192.0.2.4", "other", "dev-1")
    assert ManualIdentity(toml, path).entries() == {"192.0.2.1": ManualEntry("wallpad"),
                                                    "192.0.2.4": ManualEntry("other", "dev-1")}
    m.set("192.0.2.1", "", "")  # clearing also hides the toml default
    assert "192.0.2.1" not in ManualIdentity(toml, path).entries()
    for args in (("x", "speaker", ""), ("192.0.2.4", "boss", ""), ("192.0.2.4", "speaker", "a b; rm")):
        try:
            m.set(*args)
            raise AssertionError(args)
        except ValueError:
            pass
    assert "pw" not in json.dumps(json.loads(open(path).read()))


def test_keychain_mdat_reads_metadata_only():
    out = (b'keychain: "login.keychain-db"\n    "mdat"<timedate>=0x3230  "20261208100000Z\\000"\n')
    run = RecordingRun(out)
    assert get_keychain_mdat("specmon-remote-debug", "debug-user", run=run).startswith("20261208100000Z")
    argv = run.calls[0][0]
    assert "-w" not in argv and "-g" not in argv
    assert get_keychain_mdat("s", "a", run=RecordingRun(rc=44)) is None


def _wait(cond, timeout=5.0):
    end = time.time() + timeout
    while time.time() < end and not cond():
        time.sleep(0.02)
    return cond()


def test_auth_failure_stops_retrying_until_keychain_changes(tmp_path, monkeypatch):
    calls = []
    result = {"v": "fail"}

    def fake_enable(runner, ip, req, port):
        calls.append(req.password)
        return SimpleNamespace(ip=ip, duration=120, rc=0, raw_len=5, fields={"result": result["v"]},
                               ok=result["v"] == "ok")
    monkeypatch.setattr("specmon.device.device_worker.enable", fake_enable)
    pw = {"v": SECRET}
    mdat = {"v": "m1"}
    col = make_collector(tmp_path, lambda: pw["v"])
    col._mdat_fn = lambda: mdat["v"]
    col.start()
    try:
        assert _wait(lambda: col._auth_failed_workers())
        st = col.status()
        assert st["auth_failed"] and "키체인 값 확인 필요" in st["error"]
        assert col.health()[-1]["auth_failed"] is True
        time.sleep(0.4)
        assert len(calls) == 1  # no retry with the rejected password
        col._resume_if_keychain_changed()  # mdat unchanged: still held
        time.sleep(0.2)
        assert len(calls) == 1 and col._auth_failed_workers()
        col.start()  # pressing 수집 시작 again retries once even though the keychain date is unchanged
        assert _wait(lambda: len(calls) == 2)
        assert _wait(lambda: col._auth_failed_workers())  # still rejected: held again, no retry loop
        time.sleep(0.3)
        assert len(calls) == 2
        mdat["v"], pw["v"] = "m2", "FAKE-new-pw"  # user fixed the keychain item
        result["v"] = "ok"
        col._resume_if_keychain_changed()
        assert _wait(lambda: len(calls) == 3 and not col._auth_failed_workers())
        assert calls[2] == "FAKE-new-pw" and not col.status()["auth_failed"]
    finally:
        col.stop()


def test_panel_uses_the_same_flow_as_overview(tmp_path):
    col = make_collector(tmp_path, lambda: SECRET)
    ip = "192.0.2.1"
    col.pipeline.ingest("tap", {"t": T, "kind": "flow_open", "flow": "f-a", "peer": ip + ":5000", "midstream": True})
    for i in range(30):  # undecoded mid-stream frames: only wire size and arrival time are known
        col.pipeline.ingest("tap", {"t": T + i * 0.1, "kind": "frame", "opcode": "binary", "dir": "up",
                                    "flow": "f-a", "wire_bytes": 400})
    col._discovered = [D.LabeledPeer(ip, None, None, None, "none")]
    up = col.snapshot(ip)["tap"]["uplink"]
    assert up["frames"] == 30 and abs(up["frames_per_s"] - 10.0) < 0.1 and up["wire_kbps"] > 30
    assert abs(up["interarrival_ms"]["p99"] - 100.0) < 1
    # later the device id is learned (register): the panel opened under the id still finds the frames
    col.pipeline.ingest("tap", {**REG_A, "t": T + 3.5, "flow": "f-a", "dev": "tablet_reg"})
    col._discovered = [D.LabeledPeer(ip, "tablet_reg", "meeting", "speaker", "tap")]
    assert col.snapshot("tablet_reg")["tap"]["uplink"]["frames"] == 30
    keys = [d["key"] for d in col.devices()]
    assert "tablet_reg" in keys and ip not in keys  # one row per physical device


def test_identity_endpoint_persists_and_rejects_without_header(tmp_path):
    import threading
    import urllib.error
    import urllib.request

    from specmon.ui.server import UiState, serve

    col = make_collector(tmp_path, lambda: SECRET)
    col._discovered = [D.LabeledPeer("192.0.2.4", None, None, None, "none")]
    srv = serve(UiState(["office"], lambda n: col, saves_dir=str(tmp_path / "saves")), 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d/api/identity?site=office&ip=192.0.2.4&role=wallpad" % srv.server_address[1]
    try:
        try:
            urllib.request.urlopen(urllib.request.Request(base, method="POST"), timeout=3)
            raise AssertionError("needs X-Specmon")
        except urllib.error.HTTPError as exc:
            assert exc.code == 403
        urllib.request.urlopen(urllib.request.Request(base, method="POST", headers={"X-Specmon": "1"}), timeout=3)
    finally:
        srv.shutdown()
        srv.server_close()
    assert col._discovered[0].device_type == "wallpad" and col._discovered[0].source == "manual"
    assert json.loads((tmp_path / "office" / "identity.json").read_text()) == {"192.0.2.4": {"role": "wallpad"}}
    assert col.devices()[0]["label"] == "192.0.2.4  [월패드]" and col.devices()[0]["source"] == "manual"


def burst_tracker(flows):
    tr = IdentityTracker()
    for i, ip in enumerate(flows):
        tr.add_tap({"t": 10.0, "kind": "flow_open", "flow": "f%d" % i, "peer": ip + ":5000"})
    return tr


def burst(tr, flow, t, size=30_000, kind="frame"):
    tr.add_tap({"t": t, "kind": kind, "flow": flow, "dir": "down", "wire_bytes": size})


def test_tts_burst_maps_ip_after_two_unique_matches_and_groups_frames():
    tr = burst_tracker(["192.0.2.4", "192.0.2.6"])
    for t in (100.0, 200.0):
        burst(tr, "f1", t)
        burst(tr, "f1", t + 0.4)  # same utterance: consecutive frames within 1 s
        tr.add_orc(orc(t + 1.0, "tts", "tablet_x", room="meeting"))
    burst(tr, "f0", 150.0)  # a spoken burst for another device, with a competing speaker
    tr.add_orc(orc(150.5, "tts", "tablet_y", room="living"))
    assert len(tr._bursts) == 3
    out = tr.tts_burst()
    assert out["192.0.2.6"].dev == "tablet_x" and out["192.0.2.6"].room == "meeting"
    assert "192.0.2.4" not in out  # one match, and two devices spoke: not enough


def test_tts_burst_single_match_ok_only_when_one_device_ever_spoke():
    tr = burst_tracker(["192.0.2.4"])
    burst(tr, "f0", 100.0)
    tr.add_orc(orc(101.0, "tts", "tablet_x"))
    assert tr.tts_burst()["192.0.2.4"].dev == "tablet_x"
    tr.add_orc(orc(500.0, "tts", "tablet_z"))
    assert tr.tts_burst() == {}


def test_tts_burst_ignores_small_frames_ambiguity_and_up_direction():
    tr = burst_tracker(["192.0.2.4", "192.0.2.6"])
    burst(tr, "f0", 100.0, size=1000)  # too small
    tr.add_tap({"t": 100.0, "kind": "frame", "flow": "f0", "dir": "up", "wire_bytes": 50_000})
    assert not tr._bursts
    burst(tr, "f0", 100.0)
    burst(tr, "f1", 100.8)  # two bursts share one ORC line: ambiguous
    tr.add_orc(orc(101.0, "tts", "tablet_x"))
    assert tr.tts_burst() == {}


def test_burst_precedence_between_register_and_correlation():
    ident = {"192.0.2.1": Ident("tablet_burst", "r", "speaker")}
    assert D.label_peers(PEERS, [OPEN_A], [], CORR, {}, ident)[0].source == "tts_burst"
    assert D.label_peers(PEERS, [OPEN_A, REG_A], [], CORR, {}, ident)[0].source == "tap"
    assert D.label_peers(PEERS, [OPEN_A], [], CORR, MANUAL, ident)[0].source == "manual"
