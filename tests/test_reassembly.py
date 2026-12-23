from specmon.tap.ws_tap import Reassembler, parse_packet

from .helpers import ACK, CLIENT_IP, PORT, SERVER_IP, packet


def test_in_order_and_retransmit_dropped():
    r = Reassembler()
    r.next_seq = 100
    assert r.add(100, b"abc") == (b"abc", False)
    assert r.add(100, b"abc") == (b"", False)  # exact retransmit
    assert r.add(102, b"cde") == (b"de", False)  # partial overlap
    assert r.dup_bytes == 3 + 1


def test_out_of_order_buffered_then_drained():
    r = Reassembler()
    r.next_seq = 0
    assert r.add(3, b"def") == (b"", False)
    assert r.add(6, b"ghi") == (b"", False)
    assert r.add(0, b"abc") == (b"abcdefghi", False)


def test_sequence_wraparound():
    r = Reassembler()
    r.next_seq = 0xFFFFFFFE
    assert r.add(0xFFFFFFFE, b"ab") == (b"ab", False)
    assert r.next_seq == 0
    assert r.add(0, b"cd") == (b"cd", False)


def test_gap_skip_when_buffer_bounded():
    r = Reassembler(max_segments=2, max_bytes=10_000)
    r.next_seq = 0
    r.add(10, b"x")
    r.add(20, b"y")
    data, gap = r.add(30, b"z")
    assert gap and data.startswith(b"x") and r.gap_skips == 1


def test_midstream_first_segment_sets_origin():
    r = Reassembler()
    assert r.add(5000, b"hello") == (b"hello", False)


def test_parse_packet_fields_and_padding():
    pkt = packet(CLIENT_IP, SERVER_IP, 40000, PORT, 77, ACK, b"data") + b"\x00\x00\x00"  # eth padding
    seg = parse_packet(pkt)
    assert (seg.src_ip, seg.dport, seg.seq, seg.payload) == (CLIENT_IP, PORT, 77, b"data")
    assert parse_packet(b"\x00" * 10) is None


def test_hole_keeps_later_segment_buffered():
    r = Reassembler()
    r.next_seq = 0
    assert r.add(10, b"later") == (b"", False)
    assert r.add(0, b"abc") == (b"abc", False)  # hole at 3..9: must not release b"later"
    assert r.add(3, b"defghij") == (b"defghijlater", False)
