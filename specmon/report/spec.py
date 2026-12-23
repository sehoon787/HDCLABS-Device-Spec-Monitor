"""분석 결과 → 단말 스펙 역산 리포트(report.json + report.md).

담당: 측정값만으로 만든 산식, 각 숫자 옆에 산식·가정을 붙인 표, 한국어 마크다운.
담당하지 않음: 측정(tap/analyze). CPU(MHz)·RAM 총량처럼 박스 데이터로 못 구하는 값은 만들지 않고
  "단말 측 측정 필요" 로 표시한다.
"""
from __future__ import annotations

import json
from typing import Any, Optional

from specmon import constants as C

NEEDS_DEVICE = "단말 측 측정 필요"
NO_DATA = "데이터 없음"


def row(name: str, value: Any, unit: str, formula: str, assumption: str) -> dict:
    return {"name": name, "value": value, "unit": unit, "formula": formula, "assumption": assumption}


def _active(analysis: dict) -> dict[str, dict]:
    return {d: m for d, m in analysis.get("devices", {}).items() if m["uplink"].get("frames", 0) > 0}


def _max(values: list) -> Optional[float]:
    vals = [v for v in values if v is not None]
    return max(vals) if vals else None


def _min(values: list) -> Optional[float]:
    vals = [v for v in values if v is not None]
    return min(vals) if vals else None


def _round(v: Optional[float], d: int = 1) -> Optional[float]:
    return None if v is None else round(v, d)


def uplink_section(analysis: dict) -> dict:
    act = _active(analysis)
    bps = _max([m["uplink"]["wire_bytes_per_s"] for m in act.values()])
    p999 = _max([m["uplink"]["interarrival_ms"].get("p99.9") for m in act.values()])
    gmax = _max([m["uplink"]["interarrival_ms"].get("max") for m in act.values()])
    fps = _max([m["uplink"]["frames_per_s"] for m in act.values()])
    f = "wire_bytes_per_s × gap_ms / 1000"
    asm = "박스 도착 간격 기준(망 지터 포함). 단말은 이 시간 동안 마이크 데이터를 보관해야 한다"
    rows = [
        row("프레임률(최대 기기)", fps, "frames/s", "(frames-1) / 관측 구간", "프로토콜상 100 ms 프레임 = 10 fps"),
        row("지속 비트레이트(wire, 최대 기기)", _round(bps * 8 / 1000, 2) if bps else None, "kbps",
            "wire_bytes 합 × 8 / 관측 구간", "WS 헤더+16 B 오디오 헤더 포함, TCP/IP/Wi-Fi 헤더 제외"),
        row("권장 송신 버퍼 (p99.9 gap)", _round(bps * p999 / 1000) if bps and p999 else None, "bytes",
            f, "gap = 도착 간격 p99.9 (%s ms)" % p999),
        row("권장 송신 버퍼 (max gap)", _round(bps * gmax / 1000) if bps and gmax else None, "bytes",
            f, "gap = 도착 간격 최대 (%s ms). " % gmax + asm),
    ]
    return {"id": "uplink", "title": "업링크(마이크 스트림) — 대역폭·송신 버퍼", "rows": rows, "notes": []}


def tts_memory_section(analysis: dict) -> dict:
    devs = list(analysis.get("devices", {}).values())
    wire = _max([m["tts"].get("wire_bytes", {}).get("max") for m in devs])
    data = _max([max([p["wav_data_bytes"] or 0 for p in m["playbacks"]], default=0) for m in devs])
    fmts = [(f["sample_rate"], f["channels"], f["bits"]) for m in devs for f in m["tts"].get("formats", [])
            if f["sample_rate"]]
    rows = [
        row("(a) 현재 프로토콜: 메시지 전체 버퍼", wire, "bytes", "max(play_tts WS wire_bytes)",
            "base64 WAV 전체가 텍스트 프레임 1개 — 수신 완료 전까지 전부 보관"),
        row("(a) 압축 해제 후 JSON 메시지", _max([m["tts"].get("payload_bytes_max") for m in devs]), "bytes",
            "max(play_tts payload_bytes)", "permessage-deflate 사용 시 수신 버퍼 외에 해제 버퍼도 필요"),
        row("(a) 디코딩된 WAV", _round((data or 0) + C.WAV_HEADER_BYTES) if data else None, "bytes",
            "max(wav data_bytes) + %d (헤더)" % C.WAV_HEADER_BYTES, "base64 해제 후 PCM 전체를 한 번에 보관"),
        row("(a) 합계(수신+디코딩 동시 보유 시)",
            _round((wire or 0) + (data or 0) + C.WAV_HEADER_BYTES) if wire else None, "bytes", "수신 버퍼 + 디코딩 WAV",
            "단말이 전 처리를 인플레이스로 하면 더 작아질 수 있다(단말 구현 의존)"),
    ]
    if fmts:
        worst = max(fmts, key=lambda f: f[0] * f[1] * f[2])
        rate_bps = worst[0] * worst[1] * worst[2] // 8
        for ms in C.JITTER_BUFFER_CANDIDATES_MS:
            rows.append(row("(b) 스트리밍 시 지터 버퍼 %d ms" % ms, _round(rate_bps * ms / 1000), "bytes",
                            "rate × ch × bits/8 × N ms / 1000",
                            "후보 설계값(측정 아님). 관측 최대 포맷 %d Hz/%dch/%d bit 기준" % worst))
    notes = ["(b) 는 서버가 청크로 보내도록 프로토콜을 바꿀 때만 성립한다. 현재 프로토콜은 (a).",
             "플래시/저장소 임시 파일 사용 여부는 단말 측 확인 필요(%s)." % NEEDS_DEVICE]
    return {"id": "tts_rx_memory", "title": "다운링크(TTS) — 수신 메모리", "rows": rows, "notes": notes}


def playback_section(analysis: dict) -> dict:
    devs = list(analysis.get("devices", {}).values())
    fmt_counts: dict[tuple, int] = {}
    for m in devs:
        for f in m["tts"].get("formats", []):
            if f["sample_rate"]:
                key = (f["sample_rate"], f["channels"], f["bits"])
                fmt_counts[key] = fmt_counts.get(key, 0) + f["count"]
    rows = []
    if fmt_counts:
        rates = [k[0] for k in fmt_counts]
        bits = [k[2] for k in fmt_counts]
        rows.append(row("관측 WAV 포맷", ", ".join("%dHz/%dch/%dbit×%d" % (*k, n) for k, n in fmt_counts.items()),
                        "", "play_tts WAV 헤더 집계", "하나가 알림음(ding)일 수 있음"))
        rows.append(row("DAC/코덱 최소 샘플레이트", max(rates), "Hz", "max(관측 sample_rate)",
                        "서로 다른 레이트가 섞이면 코덱이 모두 지원하거나 리샘플러 필요: %s" % sorted(set(rates))))
        rows.append(row("DAC 최소 비트 깊이", max(bits), "bit", "max(관측 bits)", ""))
        rows.append(row("재생 출력 데이터율(최대 포맷)",
                        max(k[0] * k[1] * k[2] // 8 for k in fmt_counts), "bytes/s",
                        "rate × ch × bits/8", "무압축 PCM"))
        rows.append(row("실시간 스트리밍 전송 시 다운링크(base64)",
                        _round(max(k[0] * k[1] * k[2] for k in fmt_counts) / 1000 * C.BASE64_EXPANSION, 1), "kbps",
                        "rate × ch × bits × 4/3 / 1000", "텍스트 프레임 base64 그대로 실시간 전송할 때"))
    wav_max = _max([m["tts"].get("wav_duration_ms", {}).get("max") for m in devs])
    duty = _max([m["duty"].get("playback_duty_pct") for m in devs])
    mic_frac = _max([m["duty"].get("mic_streaming_during_playback_frac") for m in devs])
    rows += [
        row("최장 단일 TTS 길이", wav_max, "ms", "max(wav duration_ms)", "WAV 헤더+크기로 계산"),
        row("재생 듀티(최대 기기)", duty, "%", "병합한 재생 구간 합 / 관측 구간",
            "재생 구간: end=playback_done(없으면 send+길이), start=end-길이"),
        row("재생 중 마이크 스트리밍 비율(최대 기기)", mic_frac, "0~1",
            "재생 구간 내 수신 프레임 수 × 100 ms / 재생 시간",
            "1 에 가까우면 전이중(에코 억제 포함) 필요 — 에코 여부 자체는 단말 녹음 필요"),
    ]
    return {"id": "playback", "title": "재생 출력·전이중", "rows": rows, "notes": []}


def mic_section(analysis: dict) -> dict:
    act = _active(analysis)
    mics = [m["mic"] for m in act.values() if m["mic"].get("frames")]
    floor = _max([m["rms_dbfs"].get("p5") for m in mics])
    dr = _min([m["dynamic_range_db"] for m in mics])
    enob = _round((dr - C.ENOB_OFFSET_DB) / C.DB_PER_BIT, 1) if dr is not None else None
    rows = [
        row("잡음 바닥(rms p5, 최악 기기)", floor, "dBFS", "p%d(rms_dbfs), 디지털 무음(%d dBFS 이하) 제외" %
            (C.NOISE_FLOOR_PERCENTILE, C.DIGITAL_SILENCE_DBFS), "DSP 처리 후 16 kHz 신호 — ADC 원신호가 아님"),
        row("사용 다이내믹 레인지(최소 기기)", dr, "dB", "p%d(peak_dbfs) − p%d(rms_dbfs)" %
            (C.PEAK_PERCENTILE, C.NOISE_FLOOR_PERCENTILE), "실제 발화·환경이 포함된 구간만 의미 있음"),
        row("요구 ENOB 힌트", enob, "bit", "(DR − %.2f) / %.2f" % (C.ENOB_OFFSET_DB, C.DB_PER_BIT),
            "하한 힌트. 마이크 감도·AEC/NS 이득 구조는 단말 측 확인 필요"),
        row("클리핑 비율(최대)", _max([m["clip_rate"] for m in mics]), "samples 비율",
            "(|s|≥32767 샘플 수) / 전체 샘플", ""),
        row("DC 오프셋 |max|", _max([m["dc_offset_abs_max"] for m in mics]), "full-scale 비율",
            "프레임 평균 / 32768", ""),
        row("디지털 무음 프레임 비율(최대)", _max([m["digital_silence_frac"] for m in mics]), "0~1",
            "rms ≤ %d dBFS 프레임 / 전체" % C.DIGITAL_SILENCE_DBFS,
            "높으면 FM1388 DSP 게이트 가능성(원인은 단말 측 확인 필요)"),
    ]
    return {"id": "mic", "title": "마이크 — ADC 요구치 힌트", "rows": rows, "notes": []}


def link_section(analysis: dict) -> dict:
    act = _active(analysis)
    rows = [
        row("seq 손실 프레임 합", sum(m["uplink"]["lost_frames"] for m in act.values()), "frames",
            "seq 점프 − 1 합", "TCP 이므로 박스 앞단 손실이 아니라 단말 내부 드롭 신호"),
        row("재연결 수 합", sum(m["connection"]["reconnects"] for m in act.values()), "회",
            "기기별 (흐름 수 − 1)", ""),
        row("최장 끊김", _max([m["connection"]["longest_disconnect_s"] for m in act.values()]), "s",
            "다음 흐름 시작 − 직전 흐름 마지막 이벤트", ""),
        row("시계 드리프트 |max|", _max([abs(m["uplink"]["drift_ppm"]) for m in act.values()
                                       if m["uplink"].get("drift_ppm") is not None]), "ppm",
            "단말 타임스탬프 vs 캡처 시각 선형 회귀 기울기 − 1",
            "캡처 시계 정밀도에 의존(박스 NTP 기준)"),
    ]
    return {"id": "link", "title": "링크 품질(보조)", "rows": rows, "notes": []}


def _join(d: dict, *keys: str) -> str:
    return " / ".join(str(d.get(k)) for k in keys)


def device_section(analysis: dict) -> dict:
    """Measured on the current T527 only. Not converted to an MCU estimate."""
    rows = []
    for dev, m in analysis.get("device_samples", {}).items():
        cls = m["app_cpu_by_class_top_pct"]
        rows += [
            row("%s CPU 합계 mean/p95/max" % dev, _join(m["cpu_total_pct"], "mean", "p95", "max"), "%",
                "/proc/stat 연속 샘플 Δbusy/Δtotal", "코어 %d개 전체 평균, 샘플 %d개" % (m["ncores"], m["samples"])),
            row("%s 앱 CPU (top 합) mean/p95/max" % dev, _join(m["app_cpu_top_pct"], "mean", "p95", "max"),
                "top %", "앱 pid 의 스레드 %CPU 합", "코어 1개 = 100. 기기 전체 대비는 JSON 의 app_cpu_of_machine_pct"),
        ]
        rows += [row("%s 앱 스레드군 %s mean/max" % (dev, name), _join(cls[name], "mean", "max"), "top %",
                     "스레드 이름 정규식 분류(constants.THREAD_CLASSES)", "이름이 안 맞으면 other 로 간다")
                 for name in ("audio_capture", "websocket", "media_player", "other") if name in cls]
        rows += [
            row("%s 실제 CPU 주파수 mean/max" % dev,
                "%s / %s" % (m["freq_khz_mean_of_cores"].get("mean"), m["freq_khz_max_seen"]), "kHz",
                "scaling_cur_freq", "거버너가 올린 값이며 필요 최소 클럭이 아니다"),
            row("%s 앱 PSS mean/max" % dev, _join(m["app_pss_kb"], "mean", "max"), "KB",
                "dumpsys meminfo TOTAL PSS", "앱 프로세스 하나만"),
            row("%s 네트워크 rx/tx mean" % dev,
                "%s / %s" % (m["net_rx_kbps"].get("mean"), m["net_tx_kbps"].get("mean")), "kbps",
                "/proc/net/dev wlan·eth Δbytes / Δt", "L2 기준(헤더 포함)"),
            row("%s 온도 최대" % dev, m["temp_c_max"].get("max"), "C", "thermal_zone*/temp", ""),
        ]
    notes = ["현 T527 기준 실측이다. MCU 로 환산한 값이 아니다(클럭·IPC·메모리 구조가 달라 환산식을 두지 않는다).",
             "수집 샘플이 없으면 이 표는 비어 있다(원격 디버그 연결 필요)."]
    return {"id": "device", "title": "현 T527 기준 실측 (MCU 환산 아님)", "rows": rows, "notes": notes}


def compression_section(analysis: dict) -> dict:
    comps = [m["compression"] for m in analysis.get("devices", {}).values() if m.get("compression")]
    ext = next((c["ext"] for c in comps if c["ext"]), None)
    ratio_up = _max([c["up"]["ratio_wire_over_raw"] for c in comps])
    ratio_dn = _max([c["down"]["ratio_wire_over_raw"] for c in comps])
    rows = [row("협상 결과", json.dumps(ext, ensure_ascii=False) if ext else "미사용 또는 미관측", "",
                "101 응답의 Sec-WebSocket-Extensions 헤더만 파싱", "다른 헤더는 읽지 않음"),
            row("측정 압축률 업링크(wire/원본)", ratio_up, "비", "Σ wire_bytes / Σ (payload+16+8)",
                "PCM 은 압축이 잘 안 되는 편 — 값이 1 에 가까울수록 압축 이득 없음"),
            row("측정 압축률 다운링크(wire/원본)", ratio_dn, "비", "Σ wire_bytes / Σ payload_bytes",
                "base64 WAV 텍스트 기준")]
    if ext:
        cb, sb = ext["client_max_window_bits"], ext["server_max_window_bits"]
        mem = C.ZLIB_DEFAULT_MEMLEVEL
        rows += [
            row("단말 deflate 메모리(업링크, 협상 wbits=%d)" % cb, (1 << (cb + 2)) + (1 << (mem + 9)), "bytes",
                "(1<<(wbits+2)) + (1<<(memLevel+9)), memLevel=%d" % mem, "zlib 공식. MCU 용 라이브러리는 다름"),
            row("단말 inflate 메모리(다운링크, 협상 wbits=%d)" % sb, (1 << sb) + C.ZLIB_INFLATE_STATE_BYTES, "bytes",
                "(1<<wbits) + inflate 상태 %d B(가정)" % C.ZLIB_INFLATE_STATE_BYTES, "zlib 기준. 라이브러리 의존"),
        ]
    rows += [row("wbits=%d 일 때 deflate 메모리" % w, (1 << (w + 2)) + (1 << (C.ZLIB_DEFAULT_MEMLEVEL + 9)), "bytes",
                 "(1<<(wbits+2)) + (1<<(memLevel+9))", "후보 설계값(측정 아님) — client_max_window_bits 로 제한 가능")
             for w in C.WINDOW_BITS_CANDIDATES]
    notes = ["압축을 끄거나 창 크기를 줄이면 단말 RAM·CPU 가 줄지만 대역폭이 늘 수 있다. 서버(uvicorn/ORC) 쪽에서"
             " 압축 비활성 또는 server/client_max_window_bits 제한이 가능한지 확인이 필요하다(설정 이름은 버전 의존).",
             "deflate/inflate CPU 비용은 박스 데이터로 알 수 없다(%s)." % NEEDS_DEVICE]
    undecoded = analysis.get("meta", {}).get("undecoded_frames", 0)
    if undecoded:
        notes.append("연결 중간 시작으로 해제 못한 프레임 %d개는 크기·시각만 기록(재접속 후 전체 해제)." % undecoded)
    return {"id": "ws_deflate", "title": "WS 압축(permessage-deflate)", "rows": rows, "notes": notes}


def cpu_section() -> dict:
    notes = [
        "박스 쪽 데이터로는 단말 CPU 클럭·사용률·RAM 총량을 구할 수 없다. MHz/MB 숫자를 추정해 쓰지 않는다.",
        "박스 데이터가 주는 것은 작업량 지표뿐이다: 마이크 %d samples/s, 재생 최대 레이트(위 표)." %
        C.UPLINK_SAMPLE_RATE_HZ,
        "필요한 단말 측 측정(%s): 프로세스별 CPU%%/스레드(top -H, dumpsys cpuinfo), PSS(dumpsys meminfo), "
        "다운샘플 루프·MediaPlayer 디코드 소요시간, AudioRecord 버퍼/오버런, 발열. "
        "상세는 docs/device-data-request.md." % NEEDS_DEVICE,
    ]
    return {"id": "cpu", "title": "CPU / 연산량", "rows": [], "notes": notes}


def per_device_table(analysis: dict) -> list[dict]:
    out = []
    for dev, m in analysis.get("devices", {}).items():
        up = m["uplink"]
        out.append({"dev": dev, "type": m.get("device_type"), "frames": up.get("frames", 0),
                    "wire_kbps": up.get("wire_kbps"),
                    "gap_p99.9_ms": up.get("interarrival_ms", {}).get("p99.9"),
                    "gap_max_ms": up.get("interarrival_ms", {}).get("max"),
                    "uptime_pct": up.get("streaming_uptime_pct"),
                    "rms_p5_dbfs": m["mic"].get("rms_dbfs", {}).get("p5"),
                    "tts_count": m["tts"].get("count", 0), "reconnects": m["connection"]["reconnects"]})
    return out


def build_report(analysis: dict) -> dict:
    return {"meta": analysis.get("meta", {}),
            "sections": [uplink_section(analysis), tts_memory_section(analysis), playback_section(analysis),
                         mic_section(analysis), link_section(analysis), device_section(analysis),
                         compression_section(analysis), cpu_section()],
            "per_device": per_device_table(analysis)}


def _cell(v: Any) -> str:
    return NO_DATA if v is None else str(v).replace("|", "\\|")


def render_markdown(report: dict) -> str:
    meta = report["meta"]
    lines = ["# 단말 스펙 역산 리포트", "",
             "관측 구간 %s s, 기기 %s 대. 모든 숫자는 박스 측 관측값으로만 만들었고, 산식과 가정을 옆에 적었다."
             % (meta.get("window_s"), meta.get("devices")), ""]
    for sec in report["sections"]:
        lines += ["## " + sec["title"], ""]
        if sec["rows"]:
            lines += ["| 항목 | 값 | 단위 | 산식 | 가정 |", "|---|---|---|---|---|"]
            lines += ["| %s | %s | %s | %s | %s |" % tuple(
                _cell(r[k]) if k == "value" else str(r[k]).replace("|", "\\|")
                for k in ("name", "value", "unit", "formula", "assumption")) for r in sec["rows"]]
            lines.append("")
        lines += ["- " + n for n in sec["notes"]] + ([""] if sec["notes"] else [])
    lines += ["## 기기별 요약", ""]
    if report["per_device"]:
        keys = list(report["per_device"][0].keys())
        lines += ["| " + " | ".join(keys) + " |", "|" + "---|" * len(keys)]
        lines += ["| " + " | ".join(_cell(d[k]) for k in keys) + " |" for d in report["per_device"]]
    lines += ["", "## 한계", "",
              "- 데이터 부족/짧은 구간이면 '%s' 로 표시된다. 분포 값은 관측 구간 동안만 유효하다." % NO_DATA,
              "- (b) 지터 버퍼 값은 후보 설계값이며 측정값이 아니다."]
    return "\n".join(lines) + "\n"


def write_report(analysis: dict, out_dir: str) -> tuple[str, str]:
    import os
    os.makedirs(out_dir, exist_ok=True)
    report = build_report(analysis)
    jpath, mpath = os.path.join(out_dir, "report.json"), os.path.join(out_dir, "report.md")
    with open(jpath, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2)
    with open(mpath, "w", encoding="utf-8") as fh:
        fh.write(render_markdown(report))
    return jpath, mpath
