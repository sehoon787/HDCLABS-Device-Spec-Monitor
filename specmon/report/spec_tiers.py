"""필수 스펙 3단(최소/중간/최대) — 관측 분포에서 마이크·스피커·CPU·RAM·네트워크·Flash 요구를 산식과 함께 만든다.

담당: 최소 = 관측 p50(여유 없음), 중간 = p99 x TIER_MID_MARGIN, 최대 = max x TIER_MAX_MARGIN + 앞으로의 조건(wss TLS, TTS 길이 상한).
  모든 셀에 basis(실측 | 추정 | 데이터 대기)·formula·inputs 를 붙인다. 근거 없는 숫자는 만들지 않는다.
  전체 기기는 지표마다 가장 나쁜 기기 값을 쓴다(merge_worst).
담당하지 않음: 데이터 조회(serve/queries.py), 화면(ui). 순수 함수 — 입력은 초 단위 행·TTS 기록·클럭 스냅샷뿐이다.
"""
from __future__ import annotations

import math
from typing import Any, Optional

import numpy as np

from specmon import constants as C

MEASURED, ESTIMATE, WAITING, NOT_APPLICABLE = "실측", "추정", "데이터 대기", "해당 없음"
TIERS = ("min", "mid", "max")
KB = 1024
PCM_BYTES_PER_S = C.UPLINK_SAMPLE_RATE_HZ * C.UPLINK_BYTES_PER_SAMPLE  # 32000 B/s
RMS_P_LOW = 5  # noise-floor percentile for the dynamic-range row
WBITS_BY_TIER = dict(zip(TIERS, C.WINDOW_BITS_CANDIDATES))
JITTER_MS_BY_TIER = dict(zip(TIERS, C.JITTER_BUFFER_CANDIDATES_MS))


def cell(value: Any, basis: str, formula: str, inputs: Optional[dict] = None) -> dict:
    return {"value": value, "basis": basis, "formula": formula, "inputs": inputs or {}}


def _waiting(formula: str, why: str) -> dict:
    return cell(None, WAITING, formula, {"사유": why})


def _row(key: str, name: str, unit: str, cells: dict, note: str = "") -> dict:
    return {"key": key, "name": name, "unit": unit, "cells": cells, "note": note}


def _vals(rows: list[dict], col: str, only_active: bool = False) -> list[float]:
    return [r[col] for r in rows if r.get(col) is not None and (not only_active or r.get("uplink_active"))]


def _r(value: Optional[float], digits: int = 1) -> Optional[float]:
    return None if value is None else round(float(value), digits)


def _levels(values: list[float]) -> dict[str, float]:
    return {"p50": float(np.percentile(values, 50)), "p99": float(np.percentile(values, C.TIER_MID_PERCENTILE)),
            "max": float(max(values))}


def tier_values(values: list[float]) -> tuple[dict[str, float], dict]:
    """(최소, 중간, 최대) = (p50, p99 x mid margin, max x max margin) and the raw inputs for the tooltip."""
    lv = _levels(values)
    out = {"min": lv["p50"], "mid": lv["p99"] * C.TIER_MID_MARGIN, "max": lv["max"] * C.TIER_MAX_MARGIN}
    return out, {"p50": _r(lv["p50"], 2), "p99": _r(lv["p99"], 2), "max": _r(lv["max"], 2), "표본": len(values),
                 "중간 여유": C.TIER_MID_MARGIN, "최대 여유": C.TIER_MAX_MARGIN}


def _obs_row(key: str, name: str, unit: str, values: list[float], formula: str, scale: float = 1.0, digits: int = 1,
             cap: Optional[float] = None, note: str = "") -> dict:
    full = "최소=p50, 중간=p99x%s, 최대=max x%s; %s" % (C.TIER_MID_MARGIN, C.TIER_MAX_MARGIN, formula)
    if not values:
        return _row(key, name, unit, {t: _waiting(full, "관측 없음") for t in TIERS}, note)
    tv, inputs = tier_values(values)
    cells = {t: cell(_r(min(v * scale, cap) if cap is not None else v * scale, digits), MEASURED, full, inputs)
             for t, v in tv.items()}
    return _row(key, name, unit, cells, note)


def _fixed_row(key: str, name: str, unit: str, value: Any, basis: str, formula: str, inputs: Optional[dict] = None,
               note: str = "") -> dict:
    c = cell(value, basis, formula, inputs) if value is not None else _waiting(formula, (inputs or {}).get("사유", "관측 없음"))
    return _row(key, name, unit, {t: c for t in TIERS}, note)


def _by_tier_row(key: str, name: str, unit: str, values: dict, basis: str, formula: str, inputs: Optional[dict] = None,
                 note: str = "") -> dict:
    return _row(key, name, unit, {t: cell(values[t], basis, formula, inputs) for t in TIERS}, note)


def _mic(rows: list[dict]) -> list[dict]:
    streaming = bool(_vals(rows, "fps", True))
    proto = "프로토콜 헤더(수신 프레임에서 확인)"
    rms = _vals(rows, "rms_dbfs")
    out = [_fixed_row("mic_rate", "마이크 와이어 샘플레이트", "Hz", C.UPLINK_SAMPLE_RATE_HZ if streaming else None, MEASURED, proto),
           _fixed_row("mic_bits", "마이크 비트 심도", "bit", C.INT16_BITS if streaming else None, MEASURED, proto),
           _fixed_row("mic_channels", "마이크 채널", "ch", 1 if streaming else None, MEASURED, proto),
           _fixed_row("mic_capture", "현 T527 캡처 포맷", "", C.CAPTURE_NOTE, ESTIMATE, "보고된 값(탭에서 직접 보이지 않음)")]
    dyn_formula = "rms 상위 - rms p%d(바닥), 중간/최대는 + 20log10(여유). peak 는 수집하지 않아 rms 로 대용" % RMS_P_LOW
    if rms:
        lv, low = _levels(rms), float(np.percentile(rms, RMS_P_LOW))
        top = {"min": lv["p50"], "mid": lv["p99"], "max": lv["max"]}
        gain = {"min": 0.0, "mid": 20 * math.log10(C.TIER_MID_MARGIN), "max": 20 * math.log10(C.TIER_MAX_MARGIN)}
        inputs = {"rms p50": _r(lv["p50"]), "rms p99": _r(lv["p99"]), "rms max": _r(lv["max"]), "rms 바닥(p%d)" % RMS_P_LOW: _r(low)}
        out.append(_row("mic_dyn", "필요 동적범위", "dB", {t: cell(_r(top[t] - low + gain[t]), ESTIMATE, dyn_formula, inputs) for t in TIERS}))
    else:
        out.append(_row("mic_dyn", "필요 동적범위", "dB", {t: _waiting(dyn_formula, "rms 관측 없음") for t in TIERS}))
    out.append(_echo_row(rows))
    out.append(_obs_row("mic_clip", "클리핑 비율", "%", _vals(rows, "clip_rate"), "클립 프레임 / 전체 프레임", 1.0, 3,
                        note="현재 수집하지 않으면 데이터 대기"))
    return out


def _echo_row(rows: list[dict]) -> dict:
    """Mic level while TTS plays minus idle level (medians). Not a TCL/ERLE: the signal is the device DSP output."""
    play = [r["rms_dbfs"] for r in rows if r.get("state") == C.STATE_TTS_PLAYING and r.get("rms_dbfs") is not None]
    idle = [r["rms_dbfs"] for r in rows if r.get("state") == C.STATE_IDLE and r.get("rms_dbfs") is not None]
    formula = "재생 중(tts_playing) rms 중앙값 - 유휴(stream_idle) rms 중앙값. " + C.ECHO_NOTE
    if len(play) < C.ECHO_MIN_SECONDS or len(idle) < C.ECHO_MIN_SECONDS:
        why = "재생/유휴 각 %d 초 이상 필요(재생 %d, 유휴 %d)" % (C.ECHO_MIN_SECONDS, len(play), len(idle))
        return _row("mic_echo", "재생 중 레벨 상승", "dB", {t: _waiting(formula, why) for t in TIERS})
    mp, mi = float(np.median(play)), float(np.median(idle))
    inputs = {"재생 중 rms 중앙값": _r(mp), "유휴 rms 중앙값": _r(mi), "표본(재생/유휴 초)": [len(play), len(idle)]}
    return _row("mic_echo", "재생 중 레벨 상승", "dB", {t: cell(_r(mp - mi), MEASURED, formula, inputs) for t in TIERS},
                C.ECHO_NOTE)


def _ref_b(row: dict) -> dict:
    """Architecture B (max tier) cells carry the sourced ESP-SR reference value in their tooltip inputs."""
    top = row["cells"]["max"]
    return {**row, "cells": {**row["cells"], "max": {**top, "inputs": {**top["inputs"], "참고값": C.ESP_SR_REF}}}}


def _speaker(rows: list[dict], tts: list[dict], concurrent: Optional[int]) -> list[dict]:
    rates = sorted({t["sample_rate"] for t in tts if t.get("sample_rate")})
    durs = [t["duration_ms"] / 1000 for t in tts if t.get("duration_ms")]
    seen = _vals(rows, "playing")
    duty = 100.0 * sum(1 for v in seen if v) / len(seen) if seen else None
    out = [_fixed_row("spk_rates", "재생 샘플레이트", "Hz", rates or None, MEASURED, "WAV 헤더(관측된 값 전체)",
                      {"사유": "TTS 관측 없음"}),
           _fixed_row("spk_bits", "재생 비트 심도", "bit", C.INT16_BITS if rates else None, ESTIMATE,
                      "보고된 16-bit WAV(헤더 비트 수는 저장하지 않음)", {"사유": "TTS 관측 없음"}),
           _obs_row("spk_len", "TTS 길이", "s", durs, "WAV 길이", 1.0, 1)]
    cap_s = C.TTS_LENGTH_CAP_MS / 1000
    obs_max = max(durs) if durs else 0.0
    na = cell(None, NOT_APPLICABLE, "최대 tier 전용 조건")
    out.append(_row("spk_cap", "TTS 길이 상한(설계)", "s", {"min": na, "mid": na, "max": cell(
        _r(max(obs_max, cap_s)), ESTIMATE, "max(관측 최대, 설정 상한 %.0f s)" % cap_s,
        {"관측 최대": _r(obs_max), "설정 상한": cap_s})}, "앞으로의 조건"))
    if duty is None:
        out.append(_row("spk_duty", "재생 점유율", "%", {t: _waiting("재생 초 / 전체 초", "행 없음") for t in TIERS}))
    else:
        f = "재생 초 / 전체 초 x 100; 중간 x%s, 최대 x%s(100 상한)" % (C.TIER_MID_MARGIN, C.TIER_MAX_MARGIN)
        inp = {"관측 점유율": _r(duty, 2), "표본(초)": len(seen)}
        out.append(_row("spk_duty", "재생 점유율", "%", {
            "min": cell(_r(duty), MEASURED, f, inp), "mid": cell(_r(min(100.0, duty * C.TIER_MID_MARGIN)), MEASURED, f, inp),
            "max": cell(_r(min(100.0, duty * C.TIER_MAX_MARGIN)), MEASURED, f, inp)}))
    if concurrent is None:
        out.append(_fixed_row("spk_conc", "최대 동시 재생 기기", "대", None, MEASURED, "구간 내 동시 재생 기기 수 최대",
                              {"사유": "전체 기기 보기에서 산출"}))
    else:
        f = "관측 최대 동시 재생; 중간 ceil(x%s), 최대 ceil(x%s)" % (C.TIER_MID_MARGIN, C.TIER_MAX_MARGIN)
        out.append(_by_tier_row("spk_conc", "최대 동시 재생 기기", "대", {
            "min": concurrent, "mid": math.ceil(concurrent * C.TIER_MID_MARGIN),
            "max": math.ceil(concurrent * C.TIER_MAX_MARGIN)}, MEASURED, f, {"관측": concurrent}))
    return out


def _state_cpu(rows: list[dict], state: str) -> list[float]:
    return [r["cpu_total"] for r in rows if r.get("state") == state and r.get("cpu_total") is not None]


def _cpu(rows: list[dict], freq_khz: Optional[list]) -> list[dict]:
    util = _vals(rows, "cpu_total")
    mhz = sum(freq_khz) / 1000 if freq_khz else None
    f_mhz = "Σ코어 cur_freq(MHz) x 기기 CPU 사용률 / 100 (최소 p50, 중간 p99x%s, 최대 max x%s, 사용률 100 상한)" % (
        C.TIER_MID_MARGIN, C.TIER_MAX_MARGIN)
    if util and mhz:
        tv, inputs = tier_values(util)
        inputs = {**inputs, "Σ cur_freq MHz(스냅샷)": _r(mhz, 0), "코어별 사용률": "미수집(합계 사용률로 근사)"}
        mhz_row = _row("cpu_mhz", "T527 사용 MHz 환산", "MHz", {
            t: cell(_r(min(v, 100.0) / 100 * mhz, 0), ESTIMATE, f_mhz, inputs) for t, v in tv.items()})
    else:
        why = "CPU 사용률 관측 없음" if not util else "cur_freq 스냅샷 없음(adb)"
        mhz_row = _row("cpu_mhz", "T527 사용 MHz 환산", "MHz", {t: _waiting(f_mhz, why) for t in TIERS})
    play, idle = _state_cpu(rows, C.STATE_TTS_PLAYING), _state_cpu(rows, C.STATE_IDLE)
    f_delta = "상태별 기기 CPU 분포 차: 재생 - 유휴(최소 p50, 중간 p99x%s, 최대 max x%s)" % (C.TIER_MID_MARGIN, C.TIER_MAX_MARGIN)
    if play and idle:
        a, b = _levels(play), _levels(idle)
        inp = {"재생 p50/p99/max": [_r(a["p50"]), _r(a["p99"]), _r(a["max"])],
               "유휴 p50/p99/max": [_r(b["p50"]), _r(b["p99"]), _r(b["max"])], "표본(재생/유휴 초)": [len(play), len(idle)]}
        delta = {"min": a["p50"] - b["p50"], "mid": (a["p99"] - b["p99"]) * C.TIER_MID_MARGIN,
                 "max": (a["max"] - b["max"]) * C.TIER_MAX_MARGIN}
        delta_row = _by_tier_row("cpu_delta", "재생 - 유휴 CPU 증가", "%p", {t: _r(v) for t, v in delta.items()}, MEASURED, f_delta, inp)
    else:
        delta_row = _row("cpu_delta", "재생 - 유휴 CPU 증가", "%p", {t: _waiting(f_delta, "재생 또는 유휴 구간 관측 없음") for t in TIERS})
    mcu_inputs = {"T527 MHz 환산(최소/중간/최대)": [mhz_row["cells"][t]["value"] for t in TIERS]}
    mcu = _row("cpu_mcu", "MCU 등급 추정", "", {t: cell(C.MCU_CLASS_TEXT[t], ESTIMATE, "아키텍처 A(스트리밍)/B(전체 수신) 기준 등급 가정 - 개발보드 벤치로 확인 필요", mcu_inputs)
                                         for t in TIERS}, "추정")
    return [mhz_row, _obs_row("cpu_app", "앱 CPU(코어 1개=100)", "%", _vals(rows, "cpu_app"), "top -H 스레드 합"),
            delta_row, _ref_b(mcu)] + _cpu_hw(rows)


def _cpu_hw(rows: list[dict]) -> list[dict]:
    """Concrete hardware numbers: T527 busy-core counts (측정) and MCU recommendations per tier (추정)."""
    busy = _vals(rows, "cores_busy")
    f_cores = "동시에 사용률 > %d %% 인 코어 수: 최소 p50, 중간 p99, 최대 max (올림)" % C.CORE_BUSY_PCT
    if busy:
        lv = _levels(busy)
        inp = {"p50": _r(lv["p50"], 2), "p99": _r(lv["p99"], 2), "max": _r(lv["max"], 2), "표본": len(busy),
               "코어 기준(%)": C.CORE_BUSY_PCT}
        cores = _row("cpu_cores", "T527 동시 사용 코어", "개", {
            t: cell(math.ceil(lv[k]), MEASURED, f_cores, inp) for t, k in zip(TIERS, ("p50", "p99", "max"))})
    else:
        cores = _row("cpu_cores", "T527 동시 사용 코어", "개", {t: _waiting(f_cores, "코어별 사용률 관측 없음(adb)") for t in TIERS})
    arch = "아키텍처 A(음성 DSP 칩 유지) / B(MCU 가 AEC·NS 수행) 가정 - 개발보드 벤치로 확인 필요"
    return [cores,
            _ref_b(_by_tier_row("cpu_mcu_cores", "MCU 코어(권장)", "개", C.MCU_CORES_TEXT, ESTIMATE,
                                "A: 1코어(네트워크·오디오 분리 시 2 권장), B: 2코어. " + arch, {}, "추정")),
            _by_tier_row("cpu_mcu_mhz", "MCU 클럭(권장)", "MHz", C.MCU_MHZ_TEXT, ESTIMATE, "MCU 등급 텍스트의 숫자 범위. " + arch, {}, "추정"),
            _by_tier_row("cpu_isa", "FPU / DSP 명령", "", C.MCU_ISA_TEXT, ESTIMATE,
                         "A: FPU 권장, B: FPU + DSP/SIMD 필수(AEC·NS 연산). " + arch, {}, "추정"),
            _fixed_row("cpu_audio_if", "오디오 인터페이스", "", C.MCU_AUDIO_IF_TEXT, ESTIMATE,
                       "마이크 I2S/PDM 1개(2ch, 현 DMIC 스테레오·48 kHz 캡처는 보고된 값), 스피커 I2S 1개(DAC/앰프), AEC 레퍼런스 출력 되먹임 경로 1개(구성 A)",
                       {"캡처": C.CAPTURE_NOTE}),
            _fixed_row("cpu_net_if", "네트워크 인터페이스", "", C.MCU_NET_IF_TEXT, ESTIMATE,
                       "이더넷 MAC(RMII) + PoE PD (기기는 PoE 급전)")]


def _tts_vals(tts: list[dict], col: str) -> list[float]:
    return [t[col] for t in tts if t.get(col)]


def _ram(rows: list[dict], tts: list[dict]) -> list[dict]:
    wire, dec = _tts_vals(tts, "wire_bytes"), _tts_vals(tts, "decoded_bytes")
    gaps = _vals(rows, C.GAP_QUANTILE_COLUMN)
    rate = max((t["sample_rate"] for t in tts if t.get("sample_rate")), default=None)
    rate_basis = MEASURED if rate else ESTIMATE
    rate = rate or C.DEFAULT_PLAYBACK_RATE_HZ
    deflate = {t: (1 << (w + 2)) + (1 << (C.ZLIB_DEFAULT_MEMLEVEL + 9)) for t, w in WBITS_BY_TIER.items()}
    inflate = {t: (1 << w) + C.ZLIB_INFLATE_STATE_BYTES for t, w in WBITS_BY_TIER.items()}
    jitter = {t: PCM_BYTES_PER_S / C.UPLINK_SAMPLE_RATE_HZ * rate * ms / 1000 for t, ms in JITTER_MS_BY_TIER.items()}
    stream_rx = 2 * C.STREAM_CHUNK_BYTES
    tls = C.TLS_BUFFER_BYTES + C.TLS_HANDSHAKE_BYTES
    stack = {"min": C.NET_STACK_BYTES, "mid": C.NET_STACK_BYTES, "max": C.NET_STACK_BYTES + tls}
    wb = ", ".join("%s=%d" % (t, w) for t, w in WBITS_BY_TIER.items())
    out = [_obs_row("ram_rx_whole", "수신 버퍼(전체 메시지)", "KB", wire, "play_tts wire bytes(base64 JSON 통째)", 1 / KB, 1),
           _fixed_row("ram_rx_stream", "수신 버퍼(스트리밍)", "KB", stream_rx / KB, ESTIMATE, "2 x %d B 청크(이중 버퍼)" % C.STREAM_CHUNK_BYTES),
           _obs_row("ram_pcm_whole", "디코드 PCM(전체)", "KB", dec, "WAV data + 44 B 헤더", 1 / KB, 1),
           _by_tier_row("ram_jitter", "재생 지터 버퍼(스트리밍)", "KB", {t: _r(v / KB) for t, v in jitter.items()}, rate_basis,
                        "재생 샘플레이트 x 2 B x 지터 ms(%s)" % ", ".join("%s=%d" % kv for kv in JITTER_MS_BY_TIER.items()),
                        {"샘플레이트 Hz": rate, "샘플레이트 출처": rate_basis}, "지터 ms 는 설계 후보값"),
           _obs_row("ram_tx", "송신 버퍼", "KB", gaps, "32000 B/s x 업링크 간격 ms / 1000", PCM_BYTES_PER_S / 1000 / KB, 1),
           _by_tier_row("ram_deflate", "deflate 송신 압축기", "KB", {t: _r(v / KB) for t, v in deflate.items()}, ESTIMATE,
                        "(1<<(wbits+2)) + (1<<(memLevel+9)), wbits %s, memLevel %d" % (wb, C.ZLIB_DEFAULT_MEMLEVEL), {}, "zlib 공식, MCU 라이브러리는 다름"),
           _by_tier_row("ram_inflate", "inflate 수신 해제기", "KB", {t: _r(v / KB) for t, v in inflate.items()}, ESTIMATE,
                        "(1<<wbits) + %d B 상태(가정), wbits %s" % (C.ZLIB_INFLATE_STATE_BYTES, wb), {}, "zlib 공식, MCU 라이브러리는 다름"),
           _by_tier_row("ram_net", "네트워크 스택 + TLS", "KB", {t: _r(v / KB) for t, v in stack.items()}, ESTIMATE,
                        "lwIP %d B (+ 최대 tier 는 wss TLS 버퍼 %d B + 핸드셰이크 %d B)" % (C.NET_STACK_BYTES, C.TLS_BUFFER_BYTES, C.TLS_HANDSHAKE_BYTES),
                        {}, "라이브러리 의존 추정")]
    return out + [_ref_b(_ram_total(out))]


def _ram_total(rows: list[dict]) -> dict:
    by = {r["key"]: r["cells"] for r in rows}
    parts = {"min": ("ram_rx_stream", "ram_jitter", "ram_tx", "ram_deflate", "ram_inflate", "ram_net"),
             "mid": ("ram_rx_stream", "ram_jitter", "ram_tx", "ram_deflate", "ram_inflate", "ram_net"),
             "max": ("ram_rx_whole", "ram_pcm_whole", "ram_tx", "ram_deflate", "ram_inflate", "ram_net")}
    formula = "최소·중간 = 구조 A(스트리밍) 항목 합, 최대 = 구조 B(전체 수신 후 재생) 항목 합 + TLS"
    cells = {}
    for t in TIERS:
        vals = [by[k][t]["value"] for k in parts[t]]
        if any(v is None for v in vals):
            cells[t] = _waiting(formula, "구성 항목 중 데이터 대기: " + ", ".join(k for k in parts[t] if by[k][t]["value"] is None))
        else:
            cells[t] = cell(_r(sum(vals)), ESTIMATE, formula, {"항목": list(parts[t])})
    return _row("ram_total", "RAM 합계(버퍼류만)", "KB", cells, "OS·앱 코드 힙 제외")


def _network(rows: list[dict], tts: list[dict]) -> list[dict]:
    wire = _vals(rows, "wire_kbps", True)
    streaming = bool(_vals(rows, "fps", True))
    down = _obs_row("net_burst", "다운링크 버스트(TTS 1건)", "KB", _tts_vals(tts, "wire_bytes"), "play_tts wire bytes", 1 / KB, 1)
    rate = max((t["sample_rate"] for t in tts if t.get("sample_rate")), default=C.DEFAULT_PLAYBACK_RATE_HZ)
    cap_kb = C.TTS_LENGTH_CAP_MS / 1000 * rate * 2 * C.BASE64_EXPANSION / KB
    obs = down["cells"]["max"]
    if obs["value"] is None or obs["value"] < cap_kb:
        down["cells"]["max"] = cell(_r(cap_kb), ESTIMATE, "TTS 상한 %.0f s x %d Hz x 2 B x 4/3(base64)" % (C.TTS_LENGTH_CAP_MS / 1000, rate),
                                    {"관측 x%s" % C.TIER_MAX_MARGIN: obs["value"], "상한 기반 KB": _r(cap_kb)})
    return [_obs_row("net_up", "업링크 wire(송신 중)", "kbps", wire, "Σ프레임 wire bytes x 8 / 1000"),
            _fixed_row("net_raw", "업링크 raw(압축 전)", "kbps", C.RAW_UPLINK_KBPS if streaming else None, MEASURED, "16 kHz x 16 bit x 1 ch"),
            down]


def _flash() -> list[dict]:
    return [_by_tier_row("flash_ota", "Flash(OTA 이중 뱅크)", "KB", {t: 2 * kb for t, kb in C.FLASH_IMAGE_KB.items()}, ESTIMATE,
                         "앱 이미지 추정 x 2 뱅크", {"이미지 KB": dict(C.FLASH_IMAGE_KB)}, "이미지 크기는 가정(constants)")]


def device_tiers(rows: list[dict], tts: list[dict], freq_khz: Optional[list] = None,
                 concurrent: Optional[int] = None) -> list[dict]:
    """Groups for one device: [{"name", "rows": [row]}]. Rows are 1 s series rows (oldest first)."""
    return [{"name": "마이크", "rows": _mic(rows)}, {"name": "스피커/DAC", "rows": _speaker(rows, tts, concurrent)},
            {"name": "CPU", "rows": _cpu(rows, freq_khz)}, {"name": "RAM", "rows": _ram(rows, tts)},
            {"name": "네트워크", "rows": _network(rows, tts)}, {"name": "Flash", "rows": _flash()}]


def _worst(cells: list[dict]) -> dict:
    nums = [c for c in cells if isinstance(c["value"], (int, float)) and not isinstance(c["value"], bool)]
    if nums:
        return max(nums, key=lambda c: c["value"])
    lists = [c for c in cells if isinstance(c["value"], list)]
    if lists:
        merged = sorted({v for c in lists for v in c["value"]})
        return {**lists[0], "value": merged}
    return next((c for c in cells if c["value"] is not None), cells[0])


def merge_worst(per_device: list[list[dict]]) -> list[dict]:
    """Per metric and tier take the worst (largest) device. Same shape as device_tiers."""
    if not per_device:
        return device_tiers([], [])
    out = []
    for gi, group in enumerate(per_device[0]):
        rows = []
        for ri, row in enumerate(group["rows"]):
            cells = {t: _worst([d[gi]["rows"][ri]["cells"][t] for d in per_device]) for t in TIERS}
            rows.append({**row, "cells": cells})
        out.append({"name": group["name"], "rows": rows})
    return out
