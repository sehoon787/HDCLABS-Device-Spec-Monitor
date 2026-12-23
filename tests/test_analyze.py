import pytest

from specmon.analyze.run import analyze

from .fixture import FRAMES, SKIPPED_SEQ, WIRE, build


@pytest.fixture(scope="module")
def result():
    ev, orc = build()
    return analyze(ev, orc, utc_offset_hours=9)


def test_flow_mapping_and_devices(result):
    assert set(result["devices"]) == {"tablet_a", "tablet_b", "tablet_z"}
    assert result["meta"]["window_s"] == 100.0
    assert "tts_join" in result["meta"]["flow_map_sources"]


def test_uplink_rates_and_intervals(result):
    up = result["devices"]["tablet_b"]["uplink"]
    n = FRAMES - len(SKIPPED_SEQ)
    span = 0.1 * (FRAMES - 1)
    assert up["frames"] == n
    assert up["frames_per_s"] == pytest.approx((n - 1) / span, rel=1e-3)
    assert up["wire_bytes_per_s"] == pytest.approx(n * WIRE / span, rel=1e-3)
    assert up["wire_kbps"] == pytest.approx(n * WIRE * 8 / 1000 / span, rel=1e-3)
    assert up["interarrival_ms"]["p50"] == pytest.approx(100.0, abs=0.01)
    assert up["interarrival_ms"]["max"] == pytest.approx(300.0, abs=0.01)
    assert up["gap_counts"] == {">200ms": 1, ">500ms": 0, ">1000ms": 0}
    assert up["lost_frames"] == 2 and up["seq_resets"] == 0
    assert up["frame_wire_bytes"]["distinct"] == {WIRE: n}
    assert up["streaming_uptime_pct"] == pytest.approx(59.8, abs=0.3)


def test_drift_ppm(result):
    assert abs(result["devices"]["tablet_b"]["uplink"]["drift_ppm"] - 500.0) < 10.0
    assert abs(result["devices"]["tablet_b"]["uplink"]["jitter_ms_std"]) < 1.0


def test_mic_levels(result):
    mic = result["devices"]["tablet_a"]["mic"]
    assert mic["rms_dbfs"]["p5"] == pytest.approx(-59.0, abs=1.1)
    assert mic["rms_dbfs"]["p50"] == pytest.approx(-50.5, abs=1.1)
    assert mic["peak_dbfs_max"] == pytest.approx(-21.0, abs=0.01)
    total_samples = (FRAMES - len(SKIPPED_SEQ) + 20) * 1600
    assert mic["clip_rate"] == pytest.approx(3 / total_samples, rel=1e-3)
    assert mic["dynamic_range_db"] == pytest.approx(mic["peak_dbfs_p99"] - mic["rms_dbfs"]["p5"], abs=0.01)


def test_tts_join_and_duty(result):
    a = result["devices"]["tablet_a"]
    tts = a["tts"]
    assert tts["count"] == 2 and tts["wire_bytes"]["max"] == 120_000
    assert tts["send_to_done_ms"]["p50"] == pytest.approx(1750.0, abs=1.0)
    first = a["playbacks"][0]
    assert first["send_to_done_ms"] == pytest.approx(1200.0, abs=0.5)
    assert first["orc_send_to_done_ms"] == pytest.approx(1200.0, abs=1.0) and first["orc_remaining_ms"] == -50
    assert first["orc_log_matched"]
    assert tts["done_minus_wav_duration_ms"]["p50"] == pytest.approx(0.5 * (200 + 300), abs=1.0)
    assert sum(tts["per_hour"].values()) == 2
    duty = a["duty"]
    assert duty["playback_s"] == pytest.approx(3.0, abs=0.01)
    assert duty["playback_duty_pct"] == pytest.approx(3.0, abs=0.05)
    assert duty["mic_streaming_during_playback_frac"] > 0.9


def test_connections(result):
    c = result["devices"]["tablet_a"]["connection"]
    assert c["flows"] == 2 and c["reconnects"] == 1
    assert c["tap_close_causes"] == {"fin": 1}
    assert c["orc_close_causes"] == {"disconnect/1005": 1}
    assert c["longest_disconnect_s"] == pytest.approx(5.0, abs=0.1)
    assert result["devices"]["tablet_z"]["uplink"]["frames"] == 0


def test_empty_input():
    assert analyze([], [])["devices"] == {}
