import json

import pytest

from specmon.analyze.run import analyze
from specmon.cli import main
from specmon.report.spec import NEEDS_DEVICE, build_report, render_markdown

from .fixture import build


@pytest.fixture(scope="module")
def report():
    ev, orc = build()
    return build_report(analyze(ev, orc))


def rows(report, sec):
    return {r["name"]: r for s in report["sections"] if s["id"] == sec for r in s["rows"]}


def test_uplink_buffer_formula(report):
    r = rows(report, "uplink")
    ev, orc = build()
    up = analyze(ev, orc)["devices"]["tablet_b"]["uplink"]
    expect = round(up["wire_bytes_per_s"] * up["interarrival_ms"]["p99.9"] / 1000, 1)
    assert r["권장 송신 버퍼 (p99.9 gap)"]["value"] == pytest.approx(expect, rel=0.02)
    assert r["권장 송신 버퍼 (max gap)"]["value"] == pytest.approx(up["wire_bytes_per_s"] * 0.3, rel=0.02)
    assert r["지속 비트레이트(wire, 최대 기기)"]["unit"] == "kbps"
    assert all(x["formula"] for x in r.values())


def test_tts_memory_and_playback(report):
    m = rows(report, "tts_rx_memory")
    assert m["(a) 현재 프로토콜: 메시지 전체 버퍼"]["value"] == 120_000
    assert m["(a) 디코딩된 WAV"]["value"] == 88_200 + 44
    assert m["(b) 스트리밍 시 지터 버퍼 200 ms"]["value"] == pytest.approx(22050 * 2 * 0.2, abs=0.1)
    p = rows(report, "playback")
    assert p["DAC/코덱 최소 샘플레이트"]["value"] == 22050
    assert p["최장 단일 TTS 길이"]["value"] == 2000.0


def test_cpu_section_has_no_invented_numbers(report):
    cpu = next(s for s in report["sections"] if s["id"] == "cpu")
    assert cpu["rows"] == [] and any(NEEDS_DEVICE in n for n in cpu["notes"])


def test_markdown_korean_with_formulas(report):
    md = render_markdown(report)
    assert "산식" in md and "가정" in md and NEEDS_DEVICE in md and "## 기기별 요약" in md


def test_cli_roundtrip(tmp_path):
    ev, orc = build()
    tap = tmp_path / "tap.jsonl"
    tap.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in ev) + "\n{truncated", encoding="utf-8")
    logs = tmp_path / "logs.txt"
    logs.write_text('2026-12-08 11:09:55,436 INFO [a.b] [tts] dev=tablet_a room=m text="첫번째"\n', encoding="utf-8")
    assert main(["parse-logs", "--in", str(logs), "--out", str(tmp_path / "orc.jsonl")]) == 0
    assert main(["analyze", "--tap", str(tap), "--orc", str(tmp_path / "orc.jsonl"),
                 "--out", str(tmp_path / "a.json")]) == 0
    assert main(["report", "--analysis", str(tmp_path / "a.json"), "--out-dir", str(tmp_path / "out")]) == 0
    assert json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))["sections"]
    assert (tmp_path / "out" / "report.md").read_text(encoding="utf-8").startswith("# 단말 스펙")
