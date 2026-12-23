from specmon.collect.orc_logs import parse_line, parse_lines

SAMPLE = """\
2026-12-08 11:09:55,436 INFO [src.services.dialog.cycle] [tts] dev=tablet_0e29 room=meeting e2e_ms=- post_ms=- cloud=ok text="거실 조명은 이미 꺼져 있습니다."
2026-12-08 11:09:58,425 INFO [src.core.device.hub] [hub] playback_done dev=tablet_0e29 remaining_ms=-49
2026-12-08 11:11:42,147 INFO [src.core.device.hub] [hub] registered dev=tablet_5d1b room=executive type=speaker
2026-12-08 11:27:11,675 INFO [src.api.device.ws] [ws] closed dev=tablet_5d1b cause=disconnect code=1005
2026-12-08 11:27:11,681 INFO [src.core.device.hub] [hub] unregistered dev=tablet_5d1b
2026-12-08 11:28:00,000 INFO [x] [wake_indicator] dev=tablet_0e29 room=meeting by=vt dbfs_avg=-41.5 dbfs_pk=-20.25 | conf=0.91
2026-12-08 11:28:01,000 INFO [x] [capture result] dev=tablet_0e29 room=meeting dur_ms=2300 | conf=0.8
2026-12-08 11:28:02,000 INFO [src.core.device.hub] [hub] muted room=meeting duration_ms=3000
2026-12-08 11:28:03,000 INFO [src.core.device.hub] [hub] DTS 싱크워드 제거 count=2 dev=tablet_0e29 bytes=640
this line is garbage
2026-12-08 11:28:04,000 INFO [x] [unknown_tag] a=1
Traceback (most recent call last):
"""


def test_sample_lines():
    ev = list(parse_lines(SAMPLE.splitlines(), utc_offset_hours=9))
    assert [e["ev"] for e in ev] == ["tts", "playback_done", "registered", "ws_closed", "unregistered",
                                     "wake_indicator", "capture_result", "muted", "dts_strip"]
    tts = ev[0]
    assert tts["dev"] == "tablet_0e29" and tts["text"] == "거실 조명은 이미 꺼져 있습니다."
    assert tts["e2e_ms"] is None and tts["cloud"] == "ok"
    assert ev[1]["remaining_ms"] == -49
    assert ev[2]["type"] == "speaker" and ev[2]["room"] == "executive"
    assert (ev[3]["cause"], ev[3]["code"]) == ("disconnect", 1005)
    assert ev[5]["dbfs_avg"] == -41.5 and ev[5]["conf"] == 0.91
    assert ev[6]["dur_ms"] == 2300 and ev[8]["count"] == 2


def test_timestamp_offset_and_unknown():
    a = parse_line(SAMPLE.splitlines()[0], utc_offset_hours=9)
    b = parse_line(SAMPLE.splitlines()[0], utc_offset_hours=0)
    assert b["t"] - a["t"] == 9 * 3600
    assert parse_line("garbage") is None and parse_line("") is None
