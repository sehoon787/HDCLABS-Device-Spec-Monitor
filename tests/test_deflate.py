import json

import wsdeflate
from wsdeflate import Inflater, parse_extensions
from wsframes import WsParser

from specmon.tap.ws_tap import Tap

from .helpers import (
    PORT,
    REQUEST,
    Conn,
    audio_payload,
    deflate_message,
    new_comp,
    pcm_sine,
    response_with,
    text_json,
    wav_b64,
    ws_frame,
)

EXT_FULL = "permessage-deflate; server_max_window_bits=12; client_no_context_takeover; client_max_window_bits=11"


def run_packets(packets):
    events = []
    tap = Tap(PORT, events.append)
    for i, pkt in enumerate(packets):
        tap.handle_frame(pkt, 1000.0 + i * 0.01)
    return tap, events


def test_parse_extensions_only_reads_that_header():
    head = b"HTTP/1.1 101 Switching Protocols\r\nX-Secret: abc\r\nSec-WebSocket-Extensions: " + EXT_FULL.encode()
    ext = parse_extensions(head)
    assert ext == {"deflate": True, "client_no_context_takeover": True, "server_no_context_takeover": False,
                   "client_max_window_bits": 11, "server_max_window_bits": 12}
    assert "abc" not in json.dumps(ext)
    assert parse_extensions(b"HTTP/1.1 101 x\r\nUpgrade: websocket") is None
    assert parse_extensions(b"HTTP/1.1 101 x\r\nSec-WebSocket-Extensions: foo") is None
    plain = parse_extensions(b"HTTP/1.1 101 x\r\nsec-websocket-extensions: permessage-deflate")
    assert plain["client_max_window_bits"] == 15 and not plain["server_no_context_takeover"]


def test_parser_accepts_rsv1_and_flags_compressed():
    p = WsParser(expect_masked=True)
    msgs = p.feed(ws_frame(2, b"abc", True, rsv1=True) + ws_frame(2, b"def", True))
    assert [(m.payload, m.compressed) for m in msgs] == [(b"abc", True), (b"def", False)]
    frag = WsParser(expect_masked=False).feed(ws_frame(1, b"he", False, fin=False, rsv1=True) +
                                              ws_frame(0, b"llo", False))
    assert frag[0].compressed and frag[0].payload == b"hello"
    bad = WsParser(expect_masked=False)
    bad.feed(ws_frame(9, b"", False, rsv1=True))
    assert bad.error == "bad_rsv1"
    rsv2 = WsParser(expect_masked=False)
    rsv2.feed(bytes([0xA2, 0x00]))
    assert rsv2.error == "rsv_bits"


def audio_frames(comp, count, same=True, no_takeover=False):
    out, sizes = [], []
    for i in range(count):
        pcm = pcm_sine(8000) if same else pcm_sine(8000 + 100 * i)
        c = new_comp() if no_takeover else comp
        body = deflate_message(c, audio_payload(i, 5000 + i * 100, pcm))
        sizes.append(len(body))
        out.append(ws_frame(2, body, True, rsv1=True))
    return out, sizes


def session(ext, up_frames, down_frames=()):
    c = Conn()
    pk = c.syn() + c.up(REQUEST) + c.down(response_with(ext))
    reg = {"type": "register", "device_id": "tablet_x", "room_id": "meeting", "device_type": "speaker"}
    pk += c.up(ws_frame(1, text_json(reg), True))  # uncompressed small text (0x81) still works
    for f in up_frames:
        pk += c.up(f)
    for f in down_frames:
        pk += c.down(f)
    return pk


def test_context_takeover_across_three_messages():
    frames, sizes = audio_frames(new_comp(), 3)
    tap, ev = run_packets(session("permessage-deflate", frames))
    audio = [e for e in ev if e["kind"] == "audio"]
    assert [a["seq"] for a in audio] == [0, 1, 2] and all(a["dev"] == "tablet_x" for a in audio)
    assert all(a["payload_bytes"] == 3200 and a["deflate"] for a in audio)
    assert audio[0]["wire_bytes"] < 3216 and audio[1]["wire_bytes"] < audio[0]["wire_bytes"] / 2  # window reused
    assert abs(audio[0]["rms_dbfs"] + 15.26) < 0.2
    opened = next(e for e in ev if e["kind"] == "flow_open")
    assert opened["ext"]["deflate"] is True and opened["ext"]["client_max_window_bits"] == 15
    assert tap.stats["undecodable_msgs"] == 0


def test_no_context_takeover_and_window_bits():
    frames, _ = audio_frames(None, 3, same=False, no_takeover=True)
    ext = "permessage-deflate; client_no_context_takeover"
    _, ev = run_packets(session(ext, frames))
    audio = [e for e in ev if e["kind"] == "audio"]
    assert [a["seq"] for a in audio] == [0, 1, 2]
    assert next(e for e in ev if e["kind"] == "flow_open")["ext"]["client_no_context_takeover"] is True
    small = [new_comp(12)]
    body = deflate_message(small[0], audio_payload(9, 1, pcm_sine(3000)))
    _, ev2 = run_packets(session("permessage-deflate; client_max_window_bits=12", [ws_frame(2, body, True, rsv1=True)]))
    assert [e["seq"] for e in ev2 if e["kind"] == "audio"] == [9]


def test_compressed_down_text_with_rsv1():
    comp = new_comp()
    tts = {"type": "play_tts", "text": "압축", "audio_b64": wav_b64(22050, 0.5)}
    down = [ws_frame(1, deflate_message(comp, text_json(tts)), False, rsv1=True),
            ws_frame(1, deflate_message(comp, text_json({"type": "mute", "duration_ms": 7})), False, rsv1=True)]
    _, ev = run_packets(session("permessage-deflate", [], down))
    play = next(e for e in ev if e.get("type") == "play_tts")
    assert play["text"] == "압축" and play["wav"]["sample_rate"] == 22050 and play["deflate"] is True
    assert play["payload_bytes"] > play["wire_bytes"]  # WAV zeros compress well
    assert next(e for e in ev if e.get("type") == "mute")["duration_ms"] == 7


def test_midstream_compressed_resync_via_chaining_is_undecodable():
    frames, _ = audio_frames(new_comp(), 6, same=False)
    c = Conn(cport=43000, c_isn=700_000, s_isn=800_000)
    pk = c.up(frames[0][40:])  # tap started inside the first frame
    for f in frames[1:]:
        pk += c.up(f)
    tap, ev = run_packets(pk)
    assert any(e["kind"] == "flow_open" and e["midstream"] for e in ev)
    frames_ev = [e for e in ev if e["kind"] == "frame"]
    assert len(frames_ev) >= 3 and all(e["decoded"] is False and e["dir"] == "up" for e in frames_ev)
    assert tap.stats["undecodable_msgs"] == len(frames_ev) and tap.stats["resync"] >= 1
    assert all(e["wire_bytes"] > 100 for e in frames_ev) and not [e for e in ev if e["kind"] == "audio"]


def test_midstream_garbage_without_chain_is_not_synced():
    c = Conn(cport=44000)
    # plausible compressed-frame header, but the next frame boundary starts with 0x55 (not a frame byte)
    fake = bytes([0xC2, 0xFE, 0x0C, 0x90]) + b"\x01\x02\x03\x04" + b"\x66" * 3216 + b"\x55\x85" + bytes(9)
    tap, ev = run_packets(c.up(fake))
    assert ev == [] and tap.stats["resync"] == 0


def test_inflater_caps_output_and_marks_broken(monkeypatch):
    monkeypatch.setattr(wsdeflate, "MAX_INFLATED_BYTES", 1000)
    comp = new_comp()
    big = deflate_message(comp, bytes(100_000))
    inf = Inflater(15, False)
    assert inf.inflate(big) is None and inf.broken
    assert inf.inflate(deflate_message(comp, b"x")) is None  # context lost until reconnect
    fresh = Inflater(15, True)
    assert fresh.inflate(deflate_message(new_comp(), b"hello")) == b"hello"


def test_analysis_and_report_include_compression_section():
    from specmon.analyze.run import analyze
    from specmon.report.spec import build_report, render_markdown

    frames, _ = audio_frames(new_comp(), 20)
    _, ev = run_packets(session("permessage-deflate; client_max_window_bits=12", frames))
    result = analyze(ev, [])
    comp = result["devices"]["tablet_x"]["compression"]
    assert comp["ext"]["client_max_window_bits"] == 12
    assert 0 < comp["up"]["ratio_wire_over_raw"] < 1 and comp["up"]["messages"] == 20
    report = build_report(result)
    sec = next(s for s in report["sections"] if s["id"] == "ws_deflate")
    names = {r["name"]: r["value"] for r in sec["rows"]}
    assert names["단말 deflate 메모리(업링크, 협상 wbits=12)"] == (1 << 14) + (1 << 17)
    assert "WS 압축(permessage-deflate)" in render_markdown(report)
