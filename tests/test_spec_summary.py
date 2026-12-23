"""Top summary cards: built only from spec_tiers output; basis propagation, waiting, endpoint over HTTP."""
import json
import threading
import urllib.request

from specmon import constants as C
from specmon.report import spec_tiers as T
from specmon.report.spec_summary import RAM_WHOLE_KEYS, build_summary
from specmon.ui.server import UiState, serve


def rows_of(n=100, **cols):
    return [{"t": 1000 + i, "state": C.STATE_IDLE, "uplink_active": 1, **{k: f(i + 1) for k, f in cols.items()}}
            for i in range(n)]


FULL_ROWS = rows_of(cpu_total=lambda i: float(i % 40), cores_busy=lambda i: float(i % 4),
                    cpu_app=lambda i: 5.0, gap_max_ms=lambda i: float(i),
                    wire_kbps=lambda i: 100.0, fps=lambda i: 10.0, rms_dbfs=lambda i: -50.0 + i / 10,
                    playing=lambda i: i % 2)
TTS = [{"sample_rate": 22050, "duration_ms": 3000, "wire_bytes": 90_000, "decoded_bytes": 66_000},
       {"sample_rate": 48000, "duration_ms": 5000, "wire_bytes": 300_000, "decoded_bytes": 220_000}]


def cards(rows, tts, freq=None):
    return {c["key"]: c for c in build_summary(T.device_tiers(rows, tts, freq))["cards"]}


def test_full_data_cards_have_headline_and_lines():
    c = cards(FULL_ROWS, TTS, [1_000_000] * 8)
    assert list(c) == ["cpu", "ram", "flash", "mic", "speaker", "network"]
    assert c["cpu"]["headline"] == "1~2코어 · 200~300 MHz" and c["cpu"]["basis"] == T.ESTIMATE
    assert c["cpu"]["sub"] == "FPU · I2S 입력 1 + 출력 1 · 이더넷 MAC"
    assert c["cpu"]["line"].startswith("T527 실측: 동시 3코어") and "MHz 환산" in c["cpu"]["line"]
    assert c["cpu"]["inputs"]["MCU 클럭"] == "추정: 200~300" and c["cpu"]["inputs"]["T527 동시 사용 코어"] == "실측: 3"
    assert c["mic"]["headline"] == "16 kHz · 16 bit" and c["mic"]["basis"] == T.MEASURED
    assert "다이내믹 레인지" in c["mic"]["line"]
    assert c["speaker"]["headline"] == "22.05 / 48" and c["speaker"]["unit"] == "kHz"
    assert c["speaker"]["line"].startswith("16 bit mono · 최장 답변")
    assert c["network"]["headline"] == "150" and c["network"]["basis"] == T.MEASURED
    assert "원본 256 kbps" in c["network"]["line"]
    assert c["flash"]["headline"] == "4" and c["flash"]["unit"] == "MB" and c["flash"]["basis"] == T.ESTIMATE
    assert c["ram"]["line"].startswith("스트리밍 시 ")


def test_ram_headline_is_sum_of_listed_parts_and_estimate_propagates():
    groups = T.device_tiers(FULL_ROWS, TTS)
    ix = {r["key"]: r["cells"] for g in groups for r in g["rows"]}
    total = sum(ix[k]["mid"]["value"] for k in RAM_WHOLE_KEYS)
    ram = {c["key"]: c for c in build_summary(groups)["cards"]}["ram"]
    shown = float(ram["headline"]) * (1024 if ram["unit"] == "MB" else 1)
    assert abs(shown - total) <= max(1.0, total * 0.06)
    assert all(k in ram["formula"] for k in RAM_WHOLE_KEYS)
    assert ix["ram_rx_whole"]["mid"]["basis"] == T.MEASURED and ram["basis"] == T.ESTIMATE  # one 추정 part -> 추정


def test_missing_data_is_waiting_not_dash():
    c = cards([], [])
    for key in ("cpu", "ram", "mic", "speaker", "network"):
        if key == "cpu":
            assert c[key]["headline"] == "1~2코어 · 200~300 MHz" and c[key]["basis"] == T.ESTIMATE  # MCU rows stay 추정
            assert c[key]["line"] == "T527 실측: 코어 수 대기 · MHz 환산 대기"
            continue
        assert c[key]["headline"] is None and c[key]["basis"] == T.WAITING, key
    assert c["flash"]["headline"] is not None  # fixed estimate needs no observation
    assert c["ram"]["inputs"]["사유"].startswith("구성 항목 데이터 대기")


class TierCollector:
    def __init__(self, name):
        self.name = name

    def status(self):
        return {"running": False}

    def spec_tiers(self, device, t0, t1):
        return {"device": device, "groups": T.device_tiers(FULL_ROWS, TTS, [1_000_000] * 8)}


def test_endpoint_over_http(tmp_path):
    state = UiState(["office"], TierCollector, default="office", saves_dir=str(tmp_path / "saves"))
    srv = serve(state, 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = "http://127.0.0.1:%d/api/spec_summary?site=office&device=all&range=600" % srv.server_address[1]
        body = json.loads(urllib.request.urlopen(url, timeout=3).read().decode("utf-8"))
        assert [c["key"] for c in body["cards"]] == ["cpu", "ram", "flash", "mic", "speaker", "network"]
        assert body["cards"][3]["headline"] == "16 kHz · 16 bit"
    finally:
        srv.shutdown()
        srv.server_close()


def test_page_has_summary_strip_and_caption():
    from specmon.ui.page import PAGE
    assert 'id="summary"' in PAGE and "function loadSummary" in PAGE
    assert "핵심 스펙 (권장 = 중간)" in PAGE and "상세 스펙" in PAGE and "필수 스펙 (실시간)" not in PAGE
    assert 'id="help-sum"' in PAGE and 'id="help-spec"' in PAGE and 'id="pop"' in PAGE
    assert "p99 x %s" % C.TIER_MID_MARGIN in PAGE and 'e.key === "Escape"' in PAGE and "closePop" in PAGE
    assert "__SIDE_AUTO_PX__" not in PAGE
