import json

from specmon.tap.ws_tap import Tap

from .helpers import PORT, REQUEST, RESPONSE, Conn, audio_payload, pcm_sine, relay_payload, text_json, wav_b64, ws_frame


def run_packets(packets, pcm_dir=None):
    events = []
    tap = Tap(PORT, events.append, pcm_dir)
    for i, pkt in enumerate(packets):
        tap.handle_frame(pkt, 1000.0 + i * 0.01)
    return tap, events


def session():
    c = Conn()
    pk = c.syn() + c.up(REQUEST) + c.down(RESPONSE)
    reg = {"type": "register", "device_id": "tablet_x", "room_id": "meeting",
           "device_type": "speaker", "capabilities": ["mic", "tts"], "firmware_version": "1.2"}
    pk += c.up(ws_frame(1, text_json(reg), True))
    for i in range(3):
        pk += c.up(ws_frame(2, audio_payload(i, 5000 + i * 100, pcm_sine(8000)), True))
    pk += c.up(ws_frame(1, text_json({"type": "ping"}), True))
    tts = {"type": "play_tts", "text": "안녕하세요", "audio_b64": wav_b64(22050, 1.0), "followup_window_ms": 0}
    pk += c.down(ws_frame(1, text_json(tts), False), mss=1448)
    pk += c.down(ws_frame(1, text_json({"type": "mute", "duration_ms": 3000}), False))
    pk += c.down(ws_frame(2, relay_payload(9, "tablet_x", "meeting", pcm_sine(500, 160)), False))
    pk += c.up(ws_frame(1, text_json({"type": "playback_done"}), True))
    return c, pk


def test_full_session_events():
    c, pk = session()
    tap, ev = run_packets(pk + c.fin())
    kinds = [e["kind"] for e in ev]
    assert kinds[0] == "flow_open" and kinds[-1] == "flow_close"
    assert ev[0]["peer"] == "192.0.2.3:40000"
    audio = [e for e in ev if e["kind"] == "audio"]
    assert [a["seq"] for a in audio] == [0, 1, 2]
    assert audio[0]["payload_bytes"] == 3200
    assert audio[0]["wire_bytes"] == 2 + 2 + 4 + 3216
    assert audio[0]["dev"] == "tablet_x" and abs(audio[0]["rms_dbfs"] + 15.26) < 0.2
    reg = next(e for e in ev if e.get("type") == "register")
    assert reg["room_id"] == "meeting" and reg["firmware_version"] == "1.2"
    tts = next(e for e in ev if e.get("type") == "play_tts")
    assert tts["text"] == "안녕하세요" and tts["wav"]["sample_rate"] == 22050
    assert abs(tts["wav"]["duration_ms"] - 1000) < 1 and tts["wire_bytes"] > 58000
    assert next(e for e in ev if e.get("type") == "mute")["duration_ms"] == 3000
    relay = next(e for e in ev if e["kind"] == "relay")
    assert relay["device_id"] == "tablet_x" and relay["payload_bytes"] == 320
    assert next(e for e in ev if e["kind"] == "flow_close")["cause"] == "fin"


def test_secret_and_headers_never_recorded():
    c, pk = session()
    tap, ev = run_packets(pk)
    blob = json.dumps(ev)
    for needle in ("TOPSECRET", "secret", "Sec-WebSocket", "Upgrade", "GET "):
        assert needle not in blob


def test_plain_http_flow_ignored():
    c = Conn(cport=41000)
    pk = c.syn() + c.up(b"GET /v1/ops/devices HTTP/1.1\r\nHost: x\r\n\r\n")
    pk += c.down(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n[]")
    tap, ev = run_packets(pk + c.fin())
    assert ev == []


def test_out_of_order_and_retransmit_packets():
    c, pk = session()
    head = pk[:6]
    body = pk[6:]
    body[2], body[3] = body[3], body[2]  # swap two segments
    tap, ev = run_packets(head + body + [body[5]] + [body[0]])  # + retransmits
    assert len([e for e in ev if e["kind"] == "audio"]) == 3
    assert len([e for e in ev if e.get("type") == "register"]) == 1


def test_midstream_resync_both_directions():
    c = Conn(cport=42000, c_isn=500_000, s_isn=900_000)
    pk = []
    # tap starts mid-stream: first captured up segment begins in the middle of a frame
    first = ws_frame(2, audio_payload(1, 1, pcm_sine(5000)), True)
    pk += c.up(first[100:], mss=1500)
    for i in range(2, 5):
        pk += c.up(ws_frame(2, audio_payload(i, i * 100, pcm_sine(5000)), True))
    tts = {"type": "play_tts", "text": "중간", "audio_b64": wav_b64(22050, 0.2)}
    pk += c.down(ws_frame(1, text_json(tts), False)[50:])  # mid TTS frame
    pk += c.down(ws_frame(1, text_json({"type": "pong"}), False))
    pk += c.down(ws_frame(1, text_json({"type": "mute", "duration_ms": 5}), False))
    tap, ev = run_packets(pk)
    assert [e["seq"] for e in ev if e["kind"] == "audio"] == [2, 3, 4]
    assert tap.stats["resync"] >= 2
    assert any(e["kind"] == "flow_open" and e["midstream"] for e in ev)
    types = [e["type"] for e in ev if e["kind"] == "text"]
    assert "mute" in types
    assert [e["dir"] for e in ev if e["kind"] == "resync"].count("up") == 1


def test_pcm_dump_only_when_enabled(tmp_path):
    c, pk = session()
    run_packets(pk)
    assert list(tmp_path.iterdir()) == []
    tap, _ = run_packets(pk, pcm_dir=str(tmp_path))
    tap.close()
    f = tmp_path / "tablet_x.s16le"
    assert f.exists() and f.stat().st_size == 3 * 3200


def test_syn_reuse_closes_old_flow():
    c, pk = session()
    c2 = Conn(cport=40000, c_isn=77777)
    tap, ev = run_packets(pk + c2.syn())
    assert ev[-1]["kind"] == "flow_close" and ev[-1]["cause"] == "syn_reuse"


def test_idle_eviction():
    c, pk = session()
    tap, ev = run_packets(pk)
    tap.tick(1000.0 + 10_000)
    assert ev[-1]["cause"] == "idle" and not tap.flows
