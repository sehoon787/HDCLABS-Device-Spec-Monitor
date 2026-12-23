from specmon.tap.ws_tap import WsParser

from .helpers import ws_frame


def test_unmasked_text_and_masked_binary():
    down = WsParser(expect_masked=False)
    msgs = down.feed(ws_frame(1, b'{"type":"pong"}', masked=False))
    assert [(m.opcode, m.payload) for m in msgs] == [(1, b'{"type":"pong"}')]
    up = WsParser(expect_masked=True)
    msgs = up.feed(ws_frame(2, b"\x01\x02\x03\x04\x05", masked=True))
    assert msgs[0].payload == b"\x01\x02\x03\x04\x05"
    assert msgs[0].wire_bytes == 2 + 4 + 5


def test_length_encodings_16_and_64_bit():
    p = WsParser(expect_masked=False)
    small, mid, big = b"a" * 125, b"b" * 3216, b"c" * 70000
    msgs = p.feed(ws_frame(2, small, False) + ws_frame(2, mid, False) + ws_frame(2, big, False))
    assert [len(m.payload) for m in msgs] == [125, 3216, 70000]
    assert [m.wire_bytes for m in msgs] == [127, 3216 + 4, 70000 + 10]
    forced = WsParser(expect_masked=False).feed(ws_frame(2, b"x" * 10, False, force_len=64))
    assert forced[0].wire_bytes == 10 + 10


def test_fragmented_message_and_control_in_between():
    p = WsParser(expect_masked=True)
    data = (ws_frame(1, b"hel", True, fin=False) + ws_frame(9, b"", True) +
            ws_frame(0, b"lo ", True, fin=False) + ws_frame(0, b"world", True, fin=True))
    msgs = p.feed(data)
    assert [(m.opcode, m.payload) for m in msgs] == [(9, b""), (1, b"hello world")]
    assert msgs[1].wire_bytes == (6 + 3) + (6 + 3) + (6 + 5)


def test_split_across_feeds_and_close_pong():
    frame = ws_frame(1, b"x" * 300, True) + ws_frame(8, b"\x03\xe8", True) + ws_frame(10, b"", True)
    p = WsParser(expect_masked=True)
    out = []
    for i in range(0, len(frame), 7):
        out += p.feed(frame[i:i + 7])
    assert [m.opcode for m in out] == [1, 8, 10]


def test_errors_set_flag_not_raise():
    p = WsParser(expect_masked=True)
    p.feed(ws_frame(1, b"hi", masked=False))  # wrong masking for client direction
    assert p.error == "mask_mismatch"
    q = WsParser(False)
    q.feed(b"\x83\x00")
    assert q.error == "bad_opcode"
    r = WsParser(False)
    r.feed(ws_frame(0, b"x", False))
    assert r.error == "orphan_continuation"
