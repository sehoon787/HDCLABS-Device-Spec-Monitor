"""Backoff + runner health with a fake clock, ORC log follower parsing, ops lines, unique labels, state file."""
import threading
from types import SimpleNamespace

from specmon.config.sites import Site
from specmon.device import discover as D
from specmon.device.ops_poll import parse_ops_lines, poll_command
from specmon.device.orc_follow import LineDeduper, OrcFollower, logs_command, parse_stream
from specmon.device.sources import Backoff, Health, SourceRunner
from specmon.serve.state import StateFile

REG = "2026-12-08 11:11:42,147 INFO [src.core.device.hub] [hub] registered dev=tablet_5d1b room=executive type=speaker"
DONE = "2026-12-08 11:11:50,000 INFO [src.core.device.hub] [hub] playback_done dev=tablet_5d1b remaining_ms=120"
PEER = "2026-12-08 11:11:51,000 INFO [src.api.device.ws] [ws] closed dev=tablet_5d1b cause=peer from=192.0.2.14 code=1000"


def test_backoff_grows_caps_and_resets():
    b = Backoff(base_s=2, cap_s=10)
    assert [b.next() for _ in range(5)] == [2, 4, 8, 10, 10]
    b.reset()
    assert b.next() == 2


def test_runner_backs_off_with_fake_clock_and_reports_health():
    now = [1000.0]
    waits: list = []
    calls = {"n": 0}

    def step(health, stop):
        calls["n"] += 1
        if calls["n"] <= 3:
            raise RuntimeError("ssh down %d" % calls["n"])
        if calls["n"] == 4:
            health.ok()  # a healthy run, then it exits -> backoff restarts from the base delay
            return
        stop.set()

    def wait(delay):
        waits.append(delay)
        now[0] += delay
        return False

    runner = SourceRunner("orc", step, clock=lambda: now[0], wait=wait, backoff=Backoff(2, 60))
    runner.run()  # synchronous: the loop exits when the step sets stop
    assert waits == [2, 4, 8, 2]  # 3 failures grow the delay; the successful run resets it
    h = runner.health.to_dict()
    assert h["retries"] == 4 and h["last_error"] == "종료됨 — 재시작" and h["last_ok"] == 1014.0


def test_health_serialises_without_secrets():
    h = Health("tap", clock=lambda: 5.0)
    h.fail("boom")
    assert h.to_dict() == {"name": "tap", "state": "재연결 중", "last_ok": None, "last_error": "boom",
                           "last_error_at": 5.0, "retries": 1}


def test_log_parser_masks_ips_dedupes_and_skips_unknown():
    lines = [REG + "\n", REG + "\n", "garbage line\n", DONE + "\n", PEER + "\n"]
    events = list(parse_stream(lines, 9.0, LineDeduper()))
    assert [e["ev"] for e in events] == ["registered", "playback_done", "ws_closed"]
    assert events[0]["dev"] == "tablet_5d1b" and events[1]["remaining_ms"] == 120
    assert "192.0.2.14" not in str(events[2]) and events[2]["from"] == "*.*.*.*"  # masked before parsing
    assert events[0]["t"] == 1_796_695_902.147  # 11:11:42.147 at UTC+9


def test_deduper_window_forgets_old_lines():
    d = LineDeduper(size=2)
    assert d.fresh("a") and not d.fresh("a") and d.fresh("b") and d.fresh("c") and d.fresh("a")


def test_follower_streams_events_and_terminates_process():
    class Proc:
        stdout = iter([REG + "\n"])
        terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

    proc, got = Proc(), []
    follower = OrcFollower(Site(name="s", box="b"), got.append, popen=lambda argv, **kw: proc)
    health = Health("orc")
    follower.step(health, threading.Event())
    assert [e["ev"] for e in got] == ["registered"] and proc.terminated and health.last_ok
    assert "docker logs -f --since 1s aibox-orchestrator" in logs_command(Site(name="s", box="b"))


def test_ops_lines_parse_and_command_is_one_loop():
    out = list(parse_ops_lines(['[{"device_id":"a","is_muted":false}]\n', "\n", "oops\n", '{"x":1}\n'],
                               clock=lambda: 12.5))
    assert out == [{"t": 12.5, "kind": "devices", "devices": [{"device_id": "a", "is_muted": False}]}]
    assert poll_command(Site(name="s", box="b")).count("curl") == 1 and "while true" in poll_command(
        Site(name="s", box="b"))


def test_device_labels_are_unique_and_identified_form():
    peers = [D.LabeledPeer("192.0.2.4", None, None, None, "none"), D.LabeledPeer("192.0.2.1", None, None, None, "none"),
             D.LabeledPeer("192.0.2.7", "tablet_5d1b", "executive", "speaker", "tap"),
             D.LabeledPeer("192.0.2.15", "tablet_5d1b", "executive", "speaker", "tap")]
    labels = D.device_labels(peers)
    assert len(set(labels)) == 4
    assert labels[2] == "192.0.2.7  [임원실 스피커]" and labels[3].startswith("192.0.2.15  [")
    assert labels[0] == "192.0.2.4  [미식별]"
    assert D.short_id("tablet_5d1b_long_identifier").startswith("table") and "…" in D.short_id("x" * 30)


def test_single_leftover_peer_matches_single_leftover_ops_device():
    peers = [D.Peer("192.0.2.3", 1), D.Peer("192.0.2.12", 2), D.Peer("192.0.2.16", 3)]
    events = [{"kind": "flow_open", "flow": "f1", "peer": "192.0.2.3:1"},
              {"kind": "text", "type": "register", "flow": "f1", "device_id": "a", "room_id": "r1"},
              {"kind": "flow_open", "flow": "f2", "peer": "192.0.2.12:2"},
              {"kind": "text", "type": "register", "flow": "f2", "device_id": "b", "room_id": "r2"}]
    ops = [{"device_id": x, "room_id": "r", "device_type": "speaker"} for x in ("a", "b", "c")]
    out = D.label_peers(peers, events, ops)
    assert out[2].dev == "c" and out[2].source == "ops"
    two_left = D.label_peers(peers, events, ops + [{"device_id": "d"}])
    assert two_left[2].dev is None  # ambiguous: stay unidentified


def test_state_file_roundtrip_and_corruption(tmp_path):
    sf = StateFile(str(tmp_path / "out" / "state.json"))
    assert sf.load() == []
    sf.save(["office", "field"])
    assert sf.load() == ["field", "office"]
    sf.path.write_text("{not json")
    assert sf.load() == []
    sf.path.write_text('{"running": [1, "office"]}')
    assert sf.load() == ["office"]
    assert SimpleNamespace(ok=True).ok


def test_serve_resumes_sites_from_state_file_and_keeps_it_on_shutdown(tmp_path, monkeypatch):
    from specmon.serve import run as R

    started: list = []

    class FakeCol:
        def __init__(self, site, out_dir, saves_dir=""):
            self.name, self.running = site.name, False

        def start(self):
            self.running = True
            started.append(self.name)

        def stop(self):
            self.running = False

        def status(self):
            return {"running": self.running}

    class FakeServer:
        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    cfg = tmp_path / "sites.toml"
    cfg.write_text('[sites.office]\nbox = "b"\n[sites.field]\nbox = "c"\n')
    out = str(tmp_path / "out")
    StateFile(out + "/state.json").save(["field"])
    monkeypatch.setattr(R, "SiteCollector", FakeCol)
    monkeypatch.setattr(R, "serve", lambda state, port: FakeServer())
    assert R.run_serve(["office"], 0, out, str(tmp_path / "saves"), str(cfg)) == 0
    assert started == ["field", "office"]  # resumed site first, then the requested one
    assert StateFile(out + "/state.json").load() == ["field", "office"]  # shutdown must not clear the resume list
    assert R.run_serve(["nope"], 0, out, str(tmp_path / "saves"), str(cfg)) == 2


def test_remote_debug_only_on_speakers_and_peers_deduped(tmp_path):
    from specmon.device.collector import SiteCollector

    col = SiteCollector(Site(name="o", box="b"), str(tmp_path), saves_dir=str(tmp_path / "saves"))
    spawned: list = []
    col._request = object()
    col._tunnel_f = col._probe_f = lambda *a: None
    peers = [D.LabeledPeer("192.0.2.2", "wp", "r", "wallpad", "tap"),
             D.LabeledPeer("192.0.2.17", None, None, None, "none"),
             D.LabeledPeer("192.0.2.18", "sp", "r", "speaker", "tap")]
    import specmon.device.collector as M
    orig = M.DeviceWorker
    fake = type("W", (), {"start": lambda s: None, "health": Health("w"), "auth_failed": False})
    M.DeviceWorker = lambda site, peer, *a, **k: spawned.append(peer.ip) or fake()
    try:
        col._spawn_workers(peers)
        assert spawned == ["192.0.2.18"]  # wallpad and unidentified are never debugged by default
        col._discovered, col.running = peers, True
        col.enable_debug("192.0.2.17")  # explicit user choice
        assert spawned == ["192.0.2.18", "192.0.2.17"]
    finally:
        M.DeviceWorker = orig
    two_conns = [D.Peer("192.0.2.3", 1), D.Peer("192.0.2.3", 2), D.Peer("192.0.2.12", 3)]
    assert len(D.label_peers(two_conns, [], [])) == 2
