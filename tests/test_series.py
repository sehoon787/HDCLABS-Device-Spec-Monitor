"""State classification, frame-event series and sample attribution on a synthetic timeline."""
from specmon import constants as C
from specmon.analyze.series import SeriesBuilder

T0 = 1_000_000
DEV = "tabA"


def build(events, **kw):
    rows: list = []
    tts: list = []
    b = SeriesBuilder(rows.extend, lambda dev, rec: tts.append((dev, rec)), **kw)
    for ev in sorted(events, key=lambda e: e["t"]):
        b.add(ev)
    b.flush_all()
    return b, {(r["dev"], r["t"]): r for r in rows}, tts


def up_frames(start, end, skip=None, wire=1800, rms=-40.0):
    out, seq, t = [], 0, start
    while t < end - 1e-9:
        seq += 1
        if not (skip and skip[0] <= t < skip[1]):
            out.append({"t": t, "kind": "audio", "dir": "up", "msg_type": 1, "flow": "f1", "dev": DEV, "seq": seq,
                        "wire_bytes": wire, "payload_bytes": 3200, "rms_dbfs": rms, "peak_dbfs": rms + 6,
                        "dev_ts_ms": int((t - start) * 1000)})
        t = round(t + 0.1, 6)
    return out


def timeline():
    ev = [{"t": T0, "kind": "flow_open", "flow": "f1", "peer": "192.0.2.3:5000"},
          {"t": T0, "kind": "text", "type": "register", "flow": "f1", "device_id": DEV, "dir": "up"}]
    ev += up_frames(T0, T0 + 30, skip=(T0 + 15.0, T0 + 15.6))
    ev.append({"t": T0 + 10.0, "kind": "text", "type": "play_tts", "dir": "down", "flow": "f1", "dev": DEV,
               "wire_bytes": 90_000, "wav": {"duration_ms": 5000, "sample_rate": 24000, "data_bytes": 240_000}})
    ev.append({"t": T0 + 14.5, "kind": "text", "type": "playback_done", "dir": "up", "flow": "f1", "dev": DEV})
    ev.append({"t": T0 + 20.0, "kind": "orc", "ev": "muted", "dev": DEV, "dur_ms": 3000})
    ev.append({"t": T0 + 25.0, "kind": "orc", "ev": "unregistered", "dev": DEV})
    ev.append({"t": T0 + 27.0, "kind": "orc", "ev": "registered", "dev": DEV})
    ev.append({"t": T0 + 5.4, "kind": "orc", "ev": "wake_indicator", "dev": DEV})
    return ev


def test_state_classification_on_synthetic_timeline():
    _, rows, tts = build(timeline())
    state = lambda s: rows[(DEV, T0 + s)]["state"]  # noqa: E731
    assert [state(s) for s in (0, 9)] == [C.STATE_IDLE] * 2
    assert [state(10), state(11)] == [C.STATE_TTS_RX] * 2  # first 2 s of the message are the receive window
    assert [state(12), state(13)] == [C.STATE_TTS_PLAYING] * 2  # until the device's playback_done at +14.5
    assert state(14) == C.STATE_IDLE
    assert [state(20), state(21), state(22)] == [C.STATE_MUTED] * 3 and state(23) == C.STATE_IDLE
    assert [state(25), state(26)] == [C.STATE_DISCONNECTED] * 2 and state(27) == C.STATE_IDLE
    assert rows[(DEV, T0 + 5)]["wake"] == 1 and rows[(DEV, T0 + 6)]["wake"] == 0
    assert tts == [(DEV, {"t": T0 + 10.0, "wire_bytes": 90_000, "decoded_bytes": 240_044, "duration_ms": 5000,
                          "sample_rate": 24000})]


def test_disconnected_beats_tts_priority():
    ev = timeline() + [{"t": T0 + 11.2, "kind": "orc", "ev": "ws_closed", "dev": DEV},
                       {"t": T0 + 13.2, "kind": "orc", "ev": "registered", "dev": DEV}]
    _, rows, _ = build(ev)
    assert rows[(DEV, T0 + 10)]["state"] == C.STATE_TTS_RX
    # a second takes the state after its last event; the link is down while the tts is still playing
    assert rows[(DEV, T0 + 11)]["state"] == rows[(DEV, T0 + 12)]["state"] == C.STATE_DISCONNECTED
    assert rows[(DEV, T0 + 13)]["state"] == C.STATE_TTS_PLAYING


def test_uplink_series_gap_seq_and_rms():
    _, rows, _ = build(timeline())
    normal = rows[(DEV, T0 + 3)]
    assert normal["fps"] == 10 and normal["uplink_active"] == 1
    assert abs(normal["wire_kbps"] - 10 * 1800 * 8 / 1000) < 1e-6 and normal["rms_dbfs"] == -40.0
    hole = rows[(DEV, T0 + 15)]  # frames 15.0..15.6 missing: 6 lost, then a 700 ms gap
    assert hole["seq_lost"] == 6 and 690 <= hole["gap_max_ms"] <= 710
    assert rows[(DEV, T0 + 16)]["seq_lost"] == 0


def test_undecoded_frame_events_count_as_uplink_and_downlink():
    ev = [{"t": T0, "kind": "flow_open", "flow": "f9", "peer": "192.0.2.8:4000", "midstream": True}]
    for i in range(20):
        ev.append({"t": T0 + i * 0.1, "kind": "frame", "flow": "f9", "dir": "up", "decoded": False,
                   "wire_bytes": 1000, "opcode": "binary"})
    ev.append({"t": T0 + 0.5, "kind": "frame", "flow": "f9", "dir": "down", "decoded": False, "wire_bytes": 2000,
               "opcode": "binary"})
    ev.append({"t": T0 + 0.5, "kind": "frame", "flow": "f9", "dir": "up", "wire_bytes": 10, "opcode": "text"})
    _, rows, _ = build(ev)
    key = ("192.0.2.8", T0)  # unidentified device: keyed by its ip
    assert rows[key]["fps"] == 10 and rows[key]["rx_fps"] == 1 and rows[key]["rx_kbps"] == 16.0


def test_flow_close_at_tap_stop_is_not_a_disconnect():
    ev = timeline()[:2] + up_frames(T0, T0 + 8)
    ev.append({"t": T0 + 6, "kind": "flow_close", "flow": "f1", "cause": "tap_stop", "dev": DEV})
    _, rows, _ = build(ev)
    assert all(r["state"] != C.STATE_DISCONNECTED for r in rows.values())


def _sample(t, busy, total, app_cpu, pss, rx, tx):
    return {"t": t, "kind": "devsample", "dev": DEV, "stat": {"total": [busy, total], "cores": []},
            "app": {"pkg": "p", "pid": 7, "pss_kb": pss},
            "threads": [{"pid": 7, "tid": 7, "cpu": app_cpu, "res_kb": 1, "name": "OkHttp WebSocket"},
                        {"pid": 7, "tid": 8, "cpu": 5.0, "res_kb": 1, "name": "AudioRecord"}],
            "net": {"wlan0": [rx, tx], "lo": [0, 0]}}


def test_device_sample_is_attributed_to_its_interval():
    ev = timeline()[:2] + up_frames(T0, T0 + 30)
    ev += [_sample(T0 + 5, 0, 0, 0, 100, 0, 0), _sample(T0 + 10, 250, 1000, 20.0, 120_000, 62_500, 125_000)]
    _, rows, _ = build(ev)
    assert rows[(DEV, T0 + 7)]["cpu_total"] == 25.0  # delta busy 250 / delta total 1000
    assert rows[(DEV, T0 + 7)]["thr_ws"] == 20.0 and rows[(DEV, T0 + 7)]["thr_audio"] == 5.0
    assert rows[(DEV, T0 + 7)]["cpu_app"] == 25.0
    assert rows[(DEV, T0 + 9)]["net_rx_kbps"] == 100.0 and rows[(DEV, T0 + 9)]["net_tx_kbps"] == 200.0
    assert rows[(DEV, T0 + 12)]["cpu_total"] is None  # outside the sampled interval: no invented value


def test_ops_poll_sets_muted_playing_and_disconnect():
    ev = timeline()[:2] + up_frames(T0, T0 + 8)
    for s in range(8):
        ev.append({"t": T0 + s + 0.5, "kind": "devices", "devices": [
            {"device_id": DEV, "is_muted": 2 <= s < 4, "is_playing_tts": 4 <= s < 6,
             "last_seen_ago_s": 99 if s >= 6 else 1}]})
    _, rows, _ = build(ev)
    got = [rows[(DEV, T0 + s)]["state"] for s in range(8)]
    assert got[:2] == [C.STATE_IDLE] * 2 and got[2:4] == [C.STATE_MUTED] * 2
    assert got[4:6] == [C.STATE_TTS_PLAYING] * 2 and got[6:] == [C.STATE_DISCONNECTED] * 2


def test_clock_jump_does_not_backfill_forever():
    ev = [{"t": 1.0, "kind": "flow_open", "flow": "f1", "peer": "192.0.2.3:1"}] + up_frames(T0, T0 + 3)
    _, rows, _ = build(ev)
    assert len(rows) < C.MAX_CATCHUP_S


def test_late_alias_moves_rows_to_device_id():
    b, rows, _ = build([{"t": T0, "kind": "flow_open", "flow": "f2", "peer": "192.0.2.12:1"}] +
                       [{"t": T0 + i, "kind": "frame", "flow": "f2", "dir": "up", "opcode": "binary",
                         "wire_bytes": 10} for i in range(3)])
    assert ("192.0.2.12", T0) in rows
    rows2: list = []
    b2 = SeriesBuilder(rows2.extend)
    b2.set_alias("192.0.2.12", "tabB")
    b2.add({"t": T0, "kind": "flow_open", "flow": "f2", "peer": "192.0.2.12:1"})
    b2.add({"t": T0, "kind": "frame", "flow": "f2", "dir": "up", "opcode": "binary", "wire_bytes": 10})
    b2.flush_all()
    assert {r["dev"] for r in rows2} == {"tabB"}


def test_frame_only_flow_stays_stream_idle_despite_stale_close_and_counts_fps():
    ev = [{"t": T0, "kind": "flow_open", "flow": "f9", "peer": "192.0.2.8:4000", "midstream": True},
          {"t": T0 + 5.0, "kind": "flow_close", "flow": "f9", "cause": "fin"}]  # another flow of the ip closed
    ev += [{"t": T0 + i * 0.1, "kind": "frame", "flow": "f9", "dir": "up", "decoded": False, "wire_bytes": 2000,
            "opcode": "binary"} for i in range(150)]
    _, rows, _ = build(ev)
    assert {rows[("192.0.2.8", T0 + s)]["state"] for s in (6, 9, 12)} == {C.STATE_IDLE}
    assert rows[("192.0.2.8", T0 + 9)]["fps"] == 10


def test_cores_busy_counts_cores_strictly_above_threshold():
    def sample(t, per_core, busy=0, total=0):
        ev = _sample(t, busy, total, 0, 1, 0, 0)
        ev["stat"]["cores"] = per_core
        return ev
    # per-core utilisation over the interval: 25 %, exactly the threshold, 21 %, 5 %, 0 %
    ev = timeline()[:2] + up_frames(T0, T0 + 30)
    ev += [sample(T0 + 5, [[0, 0]] * 5),
           sample(T0 + 10, [[25, 100], [int(C.CORE_BUSY_PCT), 100], [21, 100], [5, 100], [0, 100]], 250, 1000)]
    _, rows, _ = build(ev)
    assert rows[(DEV, T0 + 7)]["cores_busy"] == 2
    assert rows[(DEV, T0 + 12)]["cores_busy"] is None  # no sample -> no invented count
