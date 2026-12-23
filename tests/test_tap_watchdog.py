"""Tap watchdog with a fake ssh runner, fake clock and fake streamer: redeploy restart, silence restart, storm guard."""
import json
from types import SimpleNamespace

from specmon import constants as C
from specmon.config.sites import Site
from specmon.device.collector import SiteCollector
from specmon.device.sources import Health

OLD, NEW = "a" * 64, "b" * 64


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class FakeRunner:
    def __init__(self):
        self.state = "%s true" % OLD
        self.cmds = []

    def run(self, cmd, stdin=None, timeout=0):
        self.cmds.append(cmd)
        return SimpleNamespace(rc=0, out=self.state.encode(), err="")

    def check(self, cmd, **kw):
        return b"[]"


class FakeStreamer:
    instances = []

    def __init__(self, site, runner, out, on_event):
        self.stopped = False
        self.on_event = on_event
        FakeStreamer.instances.append(self)

    def start(self):
        pass

    def alive(self):
        return True

    def stop(self):
        self.stopped = True

    def error(self):
        return None


class Stop:
    """`wait(1.0)` advances the fake clock one tick and runs the scripted hook for that tick."""
    def __init__(self, clock, ticks, hook):
        self.clock, self.left, self.hook, self.tick = clock, ticks, hook, 0

    def wait(self, t):
        self.clock.now += t
        self.tick += 1
        self.hook(self.tick)
        self.left -= 1
        return self.left < 0

    def is_set(self):
        return self.left < 0


def make(tmp_path):
    FakeStreamer.instances = []
    clock, runner = Clock(), FakeRunner()
    col = SiteCollector(Site(name="office", box="b"), str(tmp_path), runner=runner, streamer_factory=FakeStreamer,
                        clock=clock, saves_dir=str(tmp_path / "saves"), password_fn=lambda: "x",
                        mdat_fn=lambda: None)
    return col, clock, runner


def tap_events(tmp_path):
    return [json.loads(line) for p in (tmp_path / "office").glob("*/tap-*.jsonl") for line in p.read_text().splitlines()
            if '"meta"' in line]


def live_ops(col, clock):
    col._ops_sink()({"t": clock(), "kind": "devices", "devices": [{"last_seen_ago_s": 1.0}]})


def test_container_id_change_restarts_tap_and_records_meta(tmp_path):
    col, clock, runner = make(tmp_path)
    health = Health("tap", clock, C.TAP_NO_EVENT_S)

    def hook(tick):
        if tick == 15:
            runner.state = "%s true" % NEW  # the redeploy
        col._tap_last_t = clock()  # traffic keeps flowing: only the id check can fire

    col._tap_step(health, Stop(clock, 40, hook))
    assert len(FakeStreamer.instances) == 2 and FakeStreamer.instances[0].stopped
    assert not any("docker rm -f specmon-tap-live" in c and "aibox" in c for c in runner.cmds)
    col.pipeline.flush()
    ev = tap_events(tmp_path)
    assert [(e["event"], e["old_id"], e["new_id"]) for e in ev] == [("orc_redeploy", OLD[:12], NEW[:12])]
    assert health.to_dict()["restarts"] == 1 and "ORC 재배포 감지 → 탭 재시작" in health.to_dict()["note"]


def test_silence_restarts_only_when_ops_shows_live_devices(tmp_path):
    col, clock, _ = make(tmp_path)
    col._tap_step(Health("tap", clock), Stop(clock, 60, lambda tick: None))  # silent but no device is live
    assert len(FakeStreamer.instances) == 1

    col, clock, _ = make(tmp_path)
    col._tap_step(Health("tap", clock), Stop(clock, 60, lambda tick: live_ops(col, clock)))
    assert len(FakeStreamer.instances) >= 2
    col.pipeline.flush()
    assert tap_events(tmp_path)[0]["event"] == "tap_restart" and tap_events(tmp_path)[0]["reason"] == "무이벤트 감시"


def test_no_restart_storm(tmp_path):
    col, clock, _ = make(tmp_path)
    ticks = 100
    col._tap_step(Health("tap", clock), Stop(clock, ticks, lambda tick: live_ops(col, clock)))
    restarts = len(FakeStreamer.instances) - 1
    assert 1 <= restarts <= ticks / C.TAP_RESTART_MIN_INTERVAL_S


def test_health_is_delayed_after_expected_interval():
    clock = Clock()
    h = Health("tap", clock, expect_s=30.0)
    h.ok()
    clock.now += 29
    assert h.to_dict()["state"] == "정상"
    clock.now += 2
    d = h.to_dict()
    assert d["state"] == "지연" and d["stale_s"] == 31.0
    h.ok()
    assert h.to_dict()["state"] == "정상"
