"""Echo-leak approximation, hardware checklist page section, architecture-B reference values."""
from specmon import constants as C
from specmon.report import hw_checklist
from specmon.report import spec_tiers as T
from specmon.report.spec_summary import build_summary


def rows_with(play_n, idle_n, play_db=-30.0, idle_db=-50.0):
    mk = lambda i, state, db: {"t": 1000 + i, "state": state, "uplink_active": 1, "rms_dbfs": db}  # noqa: E731
    return ([mk(i, C.STATE_TTS_PLAYING, play_db + (20 if i == 0 else 0)) for i in range(play_n)]
            + [mk(100 + i, C.STATE_IDLE, idle_db) for i in range(idle_n)])


def ix_of(rows):
    return {r["key"]: r for g in T.device_tiers(rows, []) for r in g["rows"]}


def test_echo_rise_is_median_difference_and_measured():
    row = ix_of(rows_with(30, 30))["mic_echo"]  # play median -30 despite one +20 dB outlier, idle -50
    c = row["cells"]["mid"]
    assert c["value"] == 20.0 and c["basis"] == T.MEASURED
    assert "TCL/ERLE 아님" in c["formula"] and "P.340" in c["formula"]


def test_echo_waits_without_enough_seconds_of_both_states():
    for play_n, idle_n in ((C.ECHO_MIN_SECONDS - 1, 50), (50, C.ECHO_MIN_SECONDS - 1), (0, 0)):
        c = ix_of(rows_with(play_n, idle_n))["mic_echo"]["cells"]["mid"]
        assert c["value"] is None and c["basis"] == T.WAITING


def test_mic_card_shows_echo_subline_only_when_value_exists():
    card = lambda rows: {c["key"]: c for c in build_summary(T.device_tiers(rows, []))["cards"]}["mic"]  # noqa: E731
    assert "재생 중 +20 dB" in card(rows_with(30, 30))["line"]
    assert "재생 중" not in card(rows_with(2, 2))["line"]


def test_checklist_is_collapsed_at_bottom_with_six_rows():
    from specmon.ui.page import PAGE
    assert len(hw_checklist.ROWS) == 6 and all(len(r) == len(hw_checklist.HEADERS) for r in hw_checklist.ROWS)
    i = PAGE.index('<details class="panel checklist"')
    assert "open" not in PAGE[i:PAGE.index(">", i)]  # collapsed by default
    assert hw_checklist.TITLE in PAGE and "IEEE 802.3af" in PAGE and "XMOS XVF3800" in PAGE
    assert i > PAGE.index('id="tiers"') and i > PAGE.index('id="savecard"')  # after the main content


def test_esp_sr_reference_only_on_architecture_b_cells():
    ix = ix_of([])
    for key in ("cpu_mcu", "cpu_mcu_cores", "ram_total"):
        cells = ix[key]["cells"]
        assert "ESP-SR" in cells["max"]["inputs"]["참고값"] and cells["max"]["basis"] in (T.ESTIMATE, T.WAITING)
        assert "참고값" not in cells["min"]["inputs"] and "참고값" not in cells["mid"]["inputs"]
