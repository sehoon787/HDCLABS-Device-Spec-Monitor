"""Spec tiers: percentile/margin math, basis labels, worst-device merge, missing data -> 데이터 대기."""
import math

from specmon import constants as C
from specmon.report import spec_tiers as T

BASES = {T.MEASURED, T.ESTIMATE, T.WAITING, T.NOT_APPLICABLE}


def rows_of(n=100, **cols):
    """n one-second rows; each column is a function of the index (1-based)."""
    return [{"t": 1000 + i, "state": C.STATE_IDLE, "uplink_active": 1,
             **{k: f(i + 1) for k, f in cols.items()}} for i in range(n)]


def by_key(groups):
    return {r["key"]: r for g in groups for r in g["rows"]}


def test_tier_values_are_p50_p99_times_margin_and_max_times_margin():
    values, inputs = T.tier_values([float(v) for v in range(1, 101)])
    assert values["min"] == 50.5
    assert math.isclose(values["mid"], 99.01 * C.TIER_MID_MARGIN)
    assert values["max"] == 100 * C.TIER_MAX_MARGIN
    assert inputs["p50"] == 50.5 and inputs["max"] == 100.0 and inputs["표본"] == 100


def test_gap_drives_send_buffer_with_measured_basis_and_formula():
    rows = rows_of(gap_max_ms=lambda i: float(i), wire_kbps=lambda i: 150.0, fps=lambda i: 10.0)
    row = by_key(T.device_tiers(rows, []))["ram_tx"]
    # 32000 B/s x gap ms / 1000 / 1024 KB
    assert row["cells"]["min"]["value"] == round(32000 * 50.5 / 1000 / 1024, 1)
    assert row["cells"]["max"]["value"] == round(32000 * 200 / 1000 / 1024, 1)
    c = row["cells"]["mid"]
    assert c["basis"] == T.MEASURED and "32000" in c["formula"] and c["inputs"]["p99"] == 99.01


def test_cpu_mhz_needs_clock_snapshot_and_caps_utilisation():
    rows = rows_of(cpu_total=lambda i: float(i))
    waiting = by_key(T.device_tiers(rows, []))["cpu_mhz"]["cells"]["min"]
    assert waiting["value"] is None and waiting["basis"] == T.WAITING
    cells = by_key(T.device_tiers(rows, [], freq_khz=[1_000_000] * 8))["cpu_mhz"]["cells"]
    assert cells["min"]["value"] == round(50.5 / 100 * 8000, 0) and cells["min"]["basis"] == T.ESTIMATE
    assert cells["mid"]["value"] == 8000 and cells["max"]["value"] == 8000  # 100 % upper bound


def test_missing_data_is_waiting_never_a_number():
    rows = by_key(T.device_tiers([], []))
    for row in rows.values():
        for tier in T.TIERS:
            cell = row["cells"][tier]
            assert cell["basis"] in BASES and isinstance(cell["formula"], str)
            if cell["basis"] == T.MEASURED:
                assert cell["value"] is not None  # a 실측 cell always carries a value
    assert rows["mic_clip"]["cells"]["max"]["basis"] == T.WAITING
    assert rows["ram_tx"]["cells"]["min"]["value"] is None
    assert rows["spk_rates"]["cells"]["min"]["basis"] == T.WAITING
    assert rows["ram_total"]["cells"]["min"]["basis"] == T.WAITING  # a component is waiting


def test_estimates_are_labelled_and_mcu_row_is_flagged():
    rows = by_key(T.device_tiers([], []))
    for key in ("cpu_mcu", "ram_deflate", "ram_net", "flash_ota"):
        assert all(rows[key]["cells"][t]["basis"] == T.ESTIMATE for t in T.TIERS)
    assert rows["cpu_mcu"]["cells"]["min"]["value"] == C.MCU_CLASS_TEXT["min"]
    deflate = rows["ram_deflate"]["cells"]
    assert deflate["max"]["value"] == round(((1 << 17) + (1 << 17)) / 1024, 1)  # wbits 15, memLevel 8


def test_tts_length_cap_is_max_of_observed_and_configured_cap():
    tts = [{"t": 1, "wire_bytes": 476_000, "decoded_bytes": 357_000, "duration_ms": 8100, "sample_rate": 22_050}]
    rows = by_key(T.device_tiers(rows_of(), tts))
    assert rows["spk_cap"]["cells"]["max"]["value"] == C.TTS_LENGTH_CAP_MS / 1000
    assert rows["spk_cap"]["cells"]["min"]["basis"] == T.NOT_APPLICABLE
    assert rows["spk_len"]["cells"]["max"]["value"] == round(8.1 * C.TIER_MAX_MARGIN, 1)
    assert rows["spk_rates"]["cells"]["min"]["value"] == [22_050]
    big = [{**tts[0], "duration_ms": 20_000}]
    assert by_key(T.device_tiers(rows_of(), big))["spk_cap"]["cells"]["max"]["value"] == 20.0


def test_max_tier_downlink_burst_uses_tts_cap_forward_condition():
    tts = [{"t": 1, "wire_bytes": 10_000, "decoded_bytes": 7_000, "duration_ms": 1000, "sample_rate": 22_050}]
    cell = by_key(T.device_tiers(rows_of(), tts))["net_burst"]["cells"]["max"]
    assert cell["basis"] == T.ESTIMATE and "상한" in cell["formula"]
    assert cell["value"] > 10_000 * C.TIER_MAX_MARGIN / 1024


def test_playback_duty_and_concurrent_players():
    rows = rows_of(playing=lambda i: 1.0 if i <= 10 else 0.0)
    out = by_key(T.device_tiers(rows, [], concurrent=2))
    duty = out["spk_duty"]["cells"]
    assert duty["min"]["value"] == 10.0 and duty["mid"]["value"] == 15.0 and duty["max"]["value"] == 20.0
    conc = out["spk_conc"]["cells"]
    assert [conc[t]["value"] for t in T.TIERS] == [2, 3, 4]
    assert by_key(T.device_tiers(rows, []))["spk_conc"]["cells"]["min"]["basis"] == T.WAITING


def test_all_devices_takes_the_worst_device_per_metric():
    calm = T.device_tiers(rows_of(gap_max_ms=lambda i: 100.0, wire_kbps=lambda i: 100.0, fps=lambda i: 10.0), [])
    jittery = T.device_tiers(rows_of(gap_max_ms=lambda i: 400.0, wire_kbps=lambda i: 90.0, fps=lambda i: 10.0), [])
    tts = [{"t": 1, "wire_bytes": 1000, "decoded_bytes": 700, "duration_ms": 1000, "sample_rate": 16_000}]
    other = T.device_tiers(rows_of(), tts)
    merged = by_key(T.merge_worst([calm, jittery, other]))
    assert merged["ram_tx"]["cells"]["min"]["value"] == by_key(jittery)["ram_tx"]["cells"]["min"]["value"]
    assert merged["net_up"]["cells"]["min"]["value"] == 100.0  # calm device is worse on bitrate
    assert merged["spk_rates"]["cells"]["min"]["value"] == [16_000]  # data from the only device that has it
    assert T.merge_worst([])[0]["name"] == "마이크"


def test_dynamic_range_uses_rms_floor_and_margin_in_db():
    rows = rows_of(rms_dbfs=lambda i: -60.0 + i * 0.4)  # -59.6 .. -20
    cells = by_key(T.device_tiers(rows, []))["mic_dyn"]["cells"]
    assert cells["min"]["basis"] == T.ESTIMATE and "peak" in cells["min"]["formula"]
    assert cells["max"]["value"] - cells["min"]["value"] > 20 * math.log10(C.TIER_MAX_MARGIN)


def test_cpu_hw_rows_measured_cores_and_estimated_mcu_numbers():
    rows = rows_of(cores_busy=lambda i: float(i % 5))  # 0..4 cores, 20 samples each
    ix = by_key(T.device_tiers(rows, [], freq_khz=[1_000_000] * 8))
    cores = ix["cpu_cores"]["cells"]
    assert [cores[t]["value"] for t in T.TIERS] == [2, 4, 4] and cores["min"]["basis"] == T.MEASURED
    assert ix["cpu_mcu_cores"]["cells"]["mid"]["value"] == "1~2"
    mhz = ix["cpu_mcu_mhz"]["cells"]
    assert mhz["min"]["value"] == "100~150" and mhz["max"]["value"] == "400+"
    assert ix["cpu_isa"]["cells"]["max"]["value"] == "FPU + DSP/SIMD"
    assert "I2S" in ix["cpu_audio_if"]["cells"]["mid"]["value"]
    assert "RMII" in ix["cpu_net_if"]["cells"]["mid"]["formula"]


def test_cpu_hw_without_adb_waits_for_t527_rows_but_keeps_mcu_estimates():
    ix = by_key(T.device_tiers(rows_of(cpu_total=lambda i: 10.0), []))
    for t in T.TIERS:
        assert ix["cpu_cores"]["cells"][t]["basis"] == T.WAITING and ix["cpu_cores"]["cells"][t]["value"] is None
        for key in ("cpu_mcu_cores", "cpu_mcu_mhz", "cpu_isa", "cpu_audio_if", "cpu_net_if"):
            c = ix[key]["cells"][t]
            assert c["basis"] == T.ESTIMATE and c["value"]
