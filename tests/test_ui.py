import json
import threading
import urllib.error
import urllib.request

import pytest

from specmon.ui.server import UiState, serve


class FakeCollector:
    def __init__(self, name, fail=False):
        self.name, self.fail, self.started = name, fail, False

    def status(self):
        return {"box": "box-" + self.name, "running": self.started, "message": "ok", "error": None}

    def discover(self):
        if self.fail:
            raise RuntimeError("box unreachable")

    def devices(self):
        return [] if self.fail else [{"key": "tablet_a", "label": "tablet_a (meeting)"}]

    def snapshot(self, key):
        return {"device": {"cpu_total_pct": 12.5}, "tap": {"uplink": {"frames_per_s": 10.0}}}

    def start(self):
        self.started = True

    def stop(self):
        self.started = False


@pytest.fixture()
def server(tmp_path):
    state = UiState(["office", "field"], lambda n: FakeCollector(n, fail=(n == "field")), default="field",
                    saves_dir=str(tmp_path / "saves"))
    srv = serve(state, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv, "http://127.0.0.1:%d" % srv.server_address[1]
    srv.shutdown()
    srv.server_close()


def get(url, headers=None, data=None, method=None):
    req = urllib.request.Request(url, headers=headers or {}, data=data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def test_binds_loopback_only(server):
    assert server[0].server_address[0] == "127.0.0.1"


def test_page_has_no_external_resources(server):
    code, body = get(server[1] + "/")
    assert code == 200 and 'id="site"' in body and 'id="device"' in body
    assert "http://" not in body.replace("http://127", "") and "https://" not in body and "<script src" not in body


def test_endpoints_with_fake_collectors(server):
    base = server[1]
    sites = json.loads(get(base + "/api/sites")[1])
    assert [s["site"] for s in sites] == ["field", "office"]  # default first
    ok = json.loads(get(base + "/api/discover?site=office")[1])
    assert ok["error"] is None and ok["devices"][0]["key"] == "tablet_a"
    bad = json.loads(get(base + "/api/discover?site=field")[1])  # unreachable site: error only for that site
    assert "box unreachable" in bad["error"] and bad["devices"] == []
    st = json.loads(get(base + "/api/state?site=office&device=tablet_a")[1])
    assert st["snapshot"]["device"]["cpu_total_pct"] == 12.5 and st["status"]["box"] == "box-office"
    assert get(base + "/api/state?site=nope")[0] == 404


def test_post_requires_header_and_starts(server):
    base = server[1]
    assert get(base + "/api/start?site=office", data=b"", method="POST")[0] == 403
    code, body = get(base + "/api/start?site=office", headers={"X-Specmon": "1"}, data=b"", method="POST")
    assert code == 200 and json.loads(body)["running"] is True
    code, body = get(base + "/api/stop?site=office", headers={"X-Specmon": "1"}, data=b"", method="POST")
    assert json.loads(body)["running"] is False


def test_bad_host_header_rejected(server):
    assert get(server[1] + "/api/sites", headers={"Host": "evil.example"})[0] == 403


def test_generated_js_passes_node_check_and_has_grafana_layout(tmp_path):
    import re
    import shutil
    import subprocess

    from specmon.ui.page import PAGE
    script = re.search(r"<script>(.*)</script>", PAGE, re.S).group(1)
    assert "__POLL_MS__" not in script and "__GAP_WARN__" not in script
    for ident in ('id="rec"', 'id="tiers"', 'id="stats"', 'id="theme"', 'id="refresh"', "confirm("):
        assert (ident in PAGE) == (ident != "confirm(")  # no window.confirm anywhere
    assert "#111217" in PAGE and "#181b1f" in PAGE
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    path = tmp_path / "page.js"
    path.write_text(script, encoding="utf-8")
    res = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_role_control_defaults_to_empty_choice_and_confirms_speaker():
    from specmon.ui.page import PAGE
    assert '["", "선택"], ["speaker", "speaker"]' in PAGE  # the empty choice comes first
    assert "원격 디버그(adb)가 켜집니다" in PAGE and 'sel.value !== "speaker"' in PAGE
