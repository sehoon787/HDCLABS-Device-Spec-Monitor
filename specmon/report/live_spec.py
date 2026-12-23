"""실시간 스펙 패널 — 초 단위 시계열과 TTS 기록에서 MCU 스펙 역산 항목을 산식과 함께 만든다.

담당: 업링크 wire/raw kbps·압축률, 송신 버퍼(간격 p99.9/max), play_tts 최대 크기·길이, 재생 샘플레이트, RAM 요인, CPU 분포.
담당하지 않음: MCU 환산 CPU/RAM 수치(만들지 않는다 — "T527 실측 → MCU 환산은 개발보드 벤치 필요").
"""
from __future__ import annotations

from typing import Optional

import numpy as np

from specmon import constants as C
from specmon.report.spec import NEEDS_DEVICE, row

CPU_NOTE = "T527 실측 → MCU 환산은 개발보드 벤치 필요"
BASE64_NOTE = "play_tts 는 WAV 를 base64 JSON 텍스트로 싣는다"


def _vals(rows: list[dict], col: str, only_active: bool = False) -> list[float]:
    return [r[col] for r in rows if r.get(col) is not None and (not only_active or r.get("uplink_active"))]


def _q(values: list[float], q: float) -> Optional[float]:
    return round(float(np.percentile(values, q)), 2) if values else None


def _mx(values: list[float]) -> Optional[float]:
    return round(float(max(values)), 2) if values else None


def _uplink(rows: list[dict]) -> list[dict]:
    wire = _vals(rows, "wire_kbps", True)
    mean = round(float(np.mean(wire)), 2) if wire else None
    gaps = _vals(rows, C.GAP_QUANTILE_COLUMN)
    out = [
        row("업링크 wire 비트레이트(송신 중 평균)", mean, "kbps", "Σ프레임 wire bytes × 8 / 1000 (초 평균)", "송신 중인 초만"),
        row("업링크 raw 비트레이트", C.RAW_UPLINK_KBPS, "kbps", "16 kHz × 16 bit × 1 ch", "프로토콜 사실(압축 전)"),
        row("압축률(wire/raw)", round(mean / C.RAW_UPLINK_KBPS, 3) if mean else None, "ratio",
            "wire kbps / raw kbps", "permessage-deflate"),
        row("업링크 fps(p50)", _q(_vals(rows, "fps", True), 50), "frames/s", "초당 도착 프레임", "프로토콜상 10 fps"),
    ]
    for label, value in (("p99.9", _q(gaps, 99.9)), ("max", _mx(gaps))):
        wire_bps = mean * 1000 / 8 if mean else None
        out.append(row("송신 버퍼(wire, 간격 %s)" % label, round(wire_bps * value / 1000) if wire_bps and value else None,
                       "bytes", "wire B/s × 간격 ms / 1000", "초별 최대 간격의 %s(망 지터 포함)" % label))
        raw_bps = C.RAW_UPLINK_KBPS * 1000 / 8
        out.append(row("송신 버퍼(raw PCM, 간격 %s)" % label, round(raw_bps * value / 1000) if value else None,
                       "bytes", "32000 B/s × 간격 ms / 1000", "압축 전 PCM 을 보관하는 경우"))
    return out


def _tts(tts: list[dict], rows: list[dict]) -> list[dict]:
    wire = [t["wire_bytes"] for t in tts if t.get("wire_bytes")]
    decoded = [t["decoded_bytes"] for t in tts if t.get("decoded_bytes")]
    dur = [t["duration_ms"] for t in tts if t.get("duration_ms")]
    rates = sorted({t["sample_rate"] for t in tts if t.get("sample_rate")})
    pss = _vals(rows, "pss_kb")
    return [
        row("play_tts 최대 wire 크기", _mx(wire), "bytes", "max(wire_bytes)", BASE64_NOTE),
        row("play_tts 최대 디코드 크기", _mx(decoded), "bytes", "max(WAV data + 44)", "한 건을 통째로 메모리에 둘 때의 PCM"),
        row("TTS 최대 길이", _mx(dur), "ms", "max(WAV 길이)", "스트리밍 재생이면 전체 버퍼 불필요"),
        row("재생 샘플레이트", rates or None, "Hz", "WAV 헤더", "DAC/I2S 클럭 후보"),
        row("앱 PSS p50 / max", [_q(pss, 50), _mx(pss)] if pss else None, "KB", "dumpsys meminfo PSS",
            "RAM 요인: 수신 버퍼 + 디코드 PCM + 송신 버퍼 + deflate 창. 합산은 " + NEEDS_DEVICE),
    ]


def _cpu(rows: list[dict]) -> list[dict]:
    tot, app = _vals(rows, "cpu_total"), _vals(rows, "cpu_app")
    return [row("기기 CPU 합계 p50 / p95 / max", [_q(tot, 50), _q(tot, 95), _mx(tot)] if tot else None, "%",
                "/proc/stat 델타", CPU_NOTE),
            row("앱 CPU(top 합, 코어 1개=100) p50 / p95 / max", [_q(app, 50), _q(app, 95), _mx(app)] if app else None,
                "%", "top -H 스레드 합", CPU_NOTE)]


def live_spec(rows: list[dict], tts: list[dict]) -> list[dict]:
    return _uplink(rows) + _tts(tts, rows) + _cpu(rows)
