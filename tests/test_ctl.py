import json

from specmon.serve import ctl


def test_default_sites_resumes_state_then_office(tmp_path):
    assert ctl.default_sites(str(tmp_path)) == ["office"]
    (tmp_path / "state.json").write_text(json.dumps({"running": ["field"]}))
    assert ctl.default_sites(str(tmp_path)) == ["field"]
    (tmp_path / "state.json").write_text(json.dumps({"running": []}))
    assert ctl.default_sites(str(tmp_path)) == ["office"]
    (tmp_path / "state.json").write_text("{broken")
    assert ctl.default_sites(str(tmp_path)) == ["office"]


def test_summarize_site_lines():
    site = {"site": "office", "running": True, "message": "ok", "auth_failed": True,
            "recording": {"active": True, "id": "X1", "elapsed_s": 3725, "size_bytes": 5 * 1024 * 1024,
                          "resumed": True},
            "sources": [{"state": "정상"}, {"state": "정상"}, {"state": "지연"}]}
    lines = ctl.summarize_site(site)
    assert lines[0] == "office: collecting - ok"
    assert lines[1] == "  REC X1  elapsed 1h02m  5.0 MB  (resumed)"
    assert lines[2] == "  sources 3: 정상 2, 지연 1"
    assert "키체인" in lines[3]


def test_summarize_stopped_site_has_no_rec_lines():
    assert ctl.summarize_site({"site": "field", "running": False}) == ["field: stopped"]


def test_status_report_server_unreachable(monkeypatch):
    def boom(port):
        raise OSError("refused")
    monkeypatch.setattr(ctl, "fetch_sites", boom)
    code, lines = ctl.status_report(8780, "42", "01:00")
    assert code == 1 and "pid 42" in lines[0] and "refused" in lines[1]
