import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from specmon.config.sites import Site, load_sites
from specmon.device import discover as D
from specmon.device.collector import SiteCollector
from specmon.device.remote_debug import ImapRequest, KeychainMissing, enable, get_password, parse_response
from specmon.device.sshrun import SshError, SshRunner
from specmon.device.tunnel import Tunnel

SECRET = "FAKE-pw-9f3a"
RESPONSE = ('<service type="reply" name="remote_debug_connect" result="ok"/>'.encode()
            + "단지서버".encode("euc-kr"))  # sender text is EUC-KR: must not break decoding


class RecordingRun:
    def __init__(self, out=b"", rc=0, raises=None):
        self.calls, self.out, self.rc, self.raises = [], out, rc, raises

    def __call__(self, argv, input=None, capture_output=True, timeout=None):
        self.calls.append((argv, input))
        if self.raises:
            raise self.raises
        return SimpleNamespace(returncode=self.rc, stdout=self.out, stderr=b"")


def test_request_never_leaks_password_but_renders_it():
    req = ImapRequest("debug-user", SECRET, 2000, 15000)
    xml = req.render()
    assert SECRET in xml and 'pw="%s"' % SECRET in xml and 'duration="2000" port="15000"' in xml
    assert xml.startswith('<request type="remote_debug"')
    assert SECRET not in repr(req) and SECRET not in str(req)
    assert SECRET not in repr(enable(SshRunner("box", RecordingRun(RESPONSE)), "192.0.2.3", req, 11000))


def test_xml_escapes_special_chars():
    xml = ImapRequest("debug-user", 'a"b<c&', 1, 2).render()
    assert 'pw="a&quot;b&lt;c&amp;"' in xml


def test_enable_sends_payload_on_stdin_only():
    run = RecordingRun(RESPONSE)
    res = enable(SshRunner("box-a", run), "192.0.2.3", ImapRequest("debug-user", SECRET, 2000, 15000), 11000)
    argv, stdin = run.calls[0]
    assert SECRET.encode() in stdin and all(SECRET not in a for a in argv)
    assert "openssl s_client -connect 192.0.2.3:11000 -quiet" in argv[-1]
    assert res.ok and res.raw_len == len(RESPONSE) and res.fields == {"result": "ok"} and res.duration == 2000
    with pytest.raises(SshError):
        enable(SshRunner("b", run), "192.0.2.3; rm -rf /", ImapRequest("a", SECRET), 11000)


def test_errors_do_not_contain_secret():
    req = ImapRequest("debug-user", SECRET)
    for run in (RecordingRun(raises=subprocess.TimeoutExpired("ssh", 1)), RecordingRun(raises=OSError("boom"))):
        with pytest.raises(SshError) as info:
            enable(SshRunner("box", run), "192.0.2.3", req, 11000)
        assert SECRET not in str(info.value)
    with pytest.raises(SshError) as info:
        SshRunner("box", RecordingRun(rc=255)).check("true")
    assert SECRET not in str(info.value)


def test_parse_response_variants():
    assert parse_response(b'<service type="reply" result="fail"/>') == {"result": "fail"}
    assert parse_response(b'<s result="OK" err="7"/>') == {"result": "ok"}  # only `result` is parsed
    assert parse_response(b"") == {}


def test_keychain_missing_and_present():
    with pytest.raises(KeychainMissing) as info:
        get_password("specmon-remote-debug", "debug-user", run=RecordingRun(rc=44))
    assert "security add-generic-password -U -s specmon-remote-debug -a debug-user -w" in str(info.value)
    with pytest.raises(KeychainMissing):
        get_password("s", "a", run=RecordingRun(raises=FileNotFoundError()))
    run = RecordingRun(SECRET.encode() + b"\n")
    assert get_password("specmon-remote-debug", "debug-user", run=run) == SECRET
    assert run.calls[0][0] == ["security", "find-generic-password", "-s", "specmon-remote-debug", "-a", "debug-user", "-w"]


def test_config_has_both_sites_without_secrets():
    sites = load_sites()
    assert sites["office"].box == "box-a" and sites["field"].box == "box-b"
    assert sites["office"].imap_port == 11000 and sites["office"].debug_port == 15000
    assert sites["office"].enable_duration == 120 and sites["office"].poll_interval_s == 5
    from specmon.config.sites import DEFAULT_PATH
    assert "pw" not in DEFAULT_PATH.read_text().lower().replace("password", "")


def test_tunnel_command_and_cleanup():
    class FakeProc:
        terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

    seen = {}

    def popen(argv, **kw):
        seen["argv"] = argv
        seen["proc"] = FakeProc()
        return seen["proc"]

    t = Tunnel("box-a", "192.0.2.3", 15000, popen=popen, port_fn=lambda: 34567, probe=lambda p: True)
    with t as tun:
        assert tun.local_port == 34567
    assert "34567:192.0.2.3:15000" in seen["argv"] and seen["argv"][-1] == "box-a"
    assert seen["argv"][:2] == ["ssh", "-N"] and seen["proc"].terminated
    with pytest.raises(SshError):
        Tunnel("b", "bad ip", 15000)


TCP = ("  sl  local_address rem_address   st tx_queue rx_queue\n"
       "   0: 020200C0:223D 030200C0:9C40 01 00000000:00000000 00:00000000 00000000     0        0 1 1 0\n"
       "   1: 020200C0:223D 0C0200C0:9C41 01 00000000:00000000 00:00000000 00000000     0        0 2 1 0\n"
       "   2: 00000000:223D 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 3 1 0\n"
       "   3: 020200C0:1F90 0900000A:9C42 01 00000000:00000000 00:00000000 00000000     0        0 4 1 0\n")


def test_proc_net_tcp_and_labeling():
    peers = D.parse_proc_net_tcp(TCP, 8765)
    assert peers == [D.Peer("192.0.2.3", 40000), D.Peer("192.0.2.12", 40001)]
    events = [{"kind": "flow_open", "flow": "f-1", "peer": "192.0.2.3:40000"},
              {"kind": "text", "type": "register", "flow": "f-1", "device_id": "tablet_a", "room_id": "meeting",
               "device_type": "speaker"}]
    labeled = D.label_peers(peers, events, [{"device_id": "tablet_a", "room_id": "x"}])
    assert labeled[0] == D.LabeledPeer("192.0.2.3", "tablet_a", "meeting", "speaker", "tap")
    assert labeled[1].source == "none"
    single = D.label_peers(peers[:1], [], [{"device_id": "tablet_z", "room_id": "r", "device_type": "speaker"}])
    assert single[0].dev == "tablet_z" and single[0].source == "ops"


class FakeStreamer:
    def __init__(self, site, runner, out, on_event):
        self.on_event = on_event

    def start(self):
        self.on_event({"t": 1.0, "kind": "flow_open", "flow": "f-1", "peer": "192.0.2.3:40000"})
        self.on_event({"t": 1.0, "kind": "text", "type": "register", "flow": "f-1", "dev": "tablet_a",
                       "device_id": "tablet_a", "room_id": "meeting", "device_type": "speaker"})

    def stop(self):
        pass

    def alive(self):
        return True

    def error(self):
        return None


class FakeRunner:
    def check(self, cmd, **kw):
        if "cat /proc/net/tcp" in cmd or "python3 -c" in cmd:
            return TCP.encode()
        return b"[]"

    def run(self, cmd, stdin=None, timeout=0):
        return SimpleNamespace(rc=0, out=RESPONSE, err="")


class FakeProbe:
    def connect(self, port):
        pass

    def sample(self, now):
        return {"t": now, "kind": "devsample", "stat": {"total": [1, 2], "cores": []}}, []

    def close(self):
        pass


class FakeTunnel:
    local_port = 1

    def __init__(self, *a):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass


class FakeLogProc:
    """Stands in for the ssh log/ops followers: no output, exits immediately (the runner then backs off)."""
    stdout = iter(())

    def poll(self):
        return 0

    def terminate(self):
        pass


def make_collector(tmp_path, password_fn):
    site = Site(name="office", box="b", poll_interval_s=0.05)
    return SiteCollector(site, str(tmp_path), runner=FakeRunner(), password_fn=password_fn, tunnel_factory=FakeTunnel,
                         probe_factory=FakeProbe, streamer_factory=FakeStreamer, popen=lambda *a, **k: FakeLogProc(),
                         discover_delay_s=0.2, saves_dir=str(tmp_path / "saves"))


def test_collector_end_to_end_with_fakes(tmp_path, monkeypatch):
    monkeypatch.setattr("specmon.device.device_worker.enable",
                        lambda runner, ip, req, port: SimpleNamespace(ip=ip, duration=120, rc=0, raw_len=5,
                                                                      fields={"result": "ok"}, ok=True))
    col = make_collector(tmp_path, lambda: SECRET)
    col.start()
    end = time.time() + 5
    def read_all() -> str:
        return "".join(p.read_text() for p in (tmp_path / "office").glob("*/dev-*.jsonl"))

    while time.time() < end and '"dev": "tablet_a"' not in read_all():
        time.sleep(0.05)
    col.stop()
    text = read_all()
    rec = next(r for r in map(json.loads, text.splitlines()) if r["dev"] == "tablet_a")
    assert rec["kind"] == "devsample"
    assert SECRET not in text and col.status()["running"] is False


def test_collector_keychain_missing_is_reported(tmp_path):
    def missing():
        raise KeychainMissing()
    col = make_collector(tmp_path, missing)
    col.start()
    st = col.status()
    assert not st["running"] and "security add-generic-password -U -s specmon-remote-debug -a debug-user -w" in st["error"]


def test_disable_action_and_expiry_logic():
    req = ImapRequest("debug-user", SECRET, 120, 15000)
    assert 'action="enable"' in req.render() and 'duration="120"' in req.render()
    run = RecordingRun(RESPONSE)
    from specmon.device.remote_debug import disable
    assert disable(SshRunner("b", run), "192.0.2.3", req, 11000).ok
    assert 'action="disable"' in run.calls[0][1].decode()
