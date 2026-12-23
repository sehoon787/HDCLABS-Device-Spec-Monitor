import math

from specmon.tap.ws_tap import level_stats, parse_audio_header, parse_relay, peek_wav

from .helpers import audio_payload, pcm_sine, relay_payload, wav_b64


def test_audio_header_stream_and_utterance():
    h = parse_audio_header(audio_payload(7, 123456, b"\x00" * 3200))
    assert (h["msg_type"], h["seq"], h["dev_ts_ms"]) == (1, 7, 123456)
    assert parse_audio_header(audio_payload(1, 1, b"", msg_type=4))["msg_type"] == 4
    assert parse_audio_header(b"\x00" * 16) is None
    assert parse_audio_header(b"\xa1\xb0") is None


def test_relay_msg_type_6():
    pcm = pcm_sine(1000, 160)
    r = parse_relay(relay_payload(3, "tablet_abc", "meeting", pcm, flags=1))
    assert (r["device_id"], r["room_id"], r["flags"], r["seq"]) == ("tablet_abc", "meeting", 1, 3)
    assert r["payload_bytes"] == len(pcm)
    assert parse_relay(audio_payload(1, 1, b"")) is None  # type 1 is not a relay


def test_level_sine_matches_theory():
    s = level_stats(pcm_sine(16384))
    assert abs(s["rms_dbfs"] - (-6.02 - 3.01)) < 0.1
    assert abs(s["peak_dbfs"] - (-6.02)) < 0.1
    assert s["clip_count"] == 0 and abs(s["dc_offset"]) < 1e-3


def test_level_silence_and_clipping_and_dc():
    z = level_stats(bytes(3200))
    assert z["rms_dbfs"] == -120.0 and z["peak_dbfs"] == -120.0
    import array
    clipped = array.array("h", [32767, -32768, 0, 5]).tobytes()
    c = level_stats(clipped)
    assert c["clip_count"] == 2 and c["peak_dbfs"] == 0.0
    dc = level_stats(array.array("h", [3277] * 100).tobytes())
    assert math.isclose(dc["dc_offset"], 0.1, abs_tol=1e-3)
    assert level_stats(b"") is None


def test_peek_wav_sizes():
    w = peek_wav(wav_b64(22050, 2.0))
    assert (w["sample_rate"], w["channels"], w["bits"]) == (22050, 1, 16)
    assert w["data_bytes"] == 22050 * 2 * 2 and abs(w["duration_ms"] - 2000.0) < 1
    ding = peek_wav(wav_b64(48000, 0.3))
    assert ding["sample_rate"] == 48000 and abs(ding["duration_ms"] - 300.0) < 1
    assert peek_wav("AAAA") is None
