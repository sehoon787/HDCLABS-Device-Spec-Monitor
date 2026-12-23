"""최상단 요약 카드 6장 — spec_tiers 결과에서 행을 고르거나 합산해 카드로 만든다.

담당: CPU·RAM·Flash·마이크·스피커/DAC·네트워크 카드(권장=중간 큰 값, 최소~최대, 핵심 한 줄, 근거 배지, 산식·입력).
  합산은 구성 항목을 formula 에 모두 적고, 구성 중 추정이 하나라도 있으면 카드는 추정, 하나라도 비면 데이터 대기.
담당하지 않음: 새 계산(spec_tiers.py 몫), 화면(ui/summary_js.py). 순수 함수 — 입력은 device_tiers/merge_worst 의 groups.
"""
from __future__ import annotations

from typing import Any, Optional

from specmon import constants as C
from specmon.report.spec_tiers import ESTIMATE, KB, MEASURED, WAITING

RAM_WHOLE_KEYS = ("ram_rx_whole", "ram_pcm_whole", "ram_tx", "ram_deflate", "ram_inflate", "ram_net")  # 현재: 전체 수신


def _index(groups: list[dict]) -> dict[str, dict]:
    return {r["key"]: r["cells"] for g in groups for r in g["rows"]}


def _fmt(v: Optional[float], digits: int = 1) -> str:
    if v is None:
        return "-"
    return ("%.*f" % (digits, v)).rstrip("0").rstrip(".") if digits else "%d" % round(v)


def _kb(v: Optional[float]) -> str:
    if v is None:
        return "-"
    return "%s MB" % _fmt(v / KB, 1) if v >= KB else "%s KB" % _fmt(v, 0)


def _card(key: str, name: str, target: str, headline: Optional[str], unit: str, basis: str, sub: str, line: str,
          formula: str, inputs: Optional[dict] = None) -> dict:
    if headline is None:
        headline, unit, basis = None, "", WAITING
    return {"key": key, "name": name, "target": target, "headline": headline, "unit": unit, "basis": basis,
            "sub": sub, "line": line, "formula": formula, "inputs": inputs or {}}


def _value(cells: dict, tier: str) -> Any:
    return cells[tier]["value"] if cells else None


def _range_text(cells: dict, unit: str, digits: int = 1) -> str:
    lo, hi = _value(cells, "min"), _value(cells, "max")
    if lo is None and hi is None:
        return "최소 - ~ 최대 -"
    return "최소 %s ~ 최대 %s %s" % (_fmt(lo, digits), _fmt(hi, digits), unit)


def _cpu(ix: dict) -> dict:
    keys = ("cpu_cores", "cpu_mcu_cores", "cpu_mcu_mhz", "cpu_isa", "cpu_audio_if", "cpu_net_if", "cpu_mhz")
    mcu_keys = ("cpu_mcu_cores", "cpu_mcu_mhz", "cpu_isa", "cpu_audio_if", "cpu_net_if")
    cores, mhz, isa, audio, net = (ix[k]["mid"] for k in mcu_keys)
    busy, eq = ix["cpu_cores"]["mid"]["value"], ix["cpu_mhz"]["mid"]["value"]
    head = "%s코어 · %s MHz" % (cores["value"], mhz["value"])
    t527 = "T527 실측: %s · %s" % ("동시 %s코어" % _fmt(busy, 0) if busy is not None else "코어 수 대기",
                                "%s MHz 환산" % _fmt(eq, 0) if eq is not None else "MHz 환산 대기")
    names = {"cpu_cores": "T527 동시 사용 코어", "cpu_mcu_cores": "MCU 코어", "cpu_mcu_mhz": "MCU 클럭",
             "cpu_isa": "FPU/DSP", "cpu_audio_if": "오디오 I/F", "cpu_net_if": "네트워크 I/F",
             "cpu_mhz": "T527 MHz 환산"}
    inputs = {names[k]: "%s: %s" % (ix[k]["mid"]["basis"], _none_wait(ix[k]["mid"]["value"])) for k in keys}
    sub = "%s · %s · %s" % (isa["value"], audio["value"], net["value"])
    return _card("cpu", "CPU", "CPU", head, "", mhz["basis"], sub, t527,
                 "권장(중간) = MCU 코어 + MCU 클럭; 항목별 근거는 입력 참고. " + mhz["formula"], inputs)


def _none_wait(v: Any) -> Any:
    return "데이터 대기" if v is None else v


def _sum_tier(ix: dict, keys: tuple, tier: str) -> tuple[Optional[float], str, list[str]]:
    """(sum, basis, waiting keys). Basis is 추정 when any part is 추정, 실측 only if every part is."""
    cells = [ix[k][tier] for k in keys]
    missing = [k for k, c in zip(keys, cells) if c["value"] is None]
    if missing:
        return None, WAITING, missing
    basis = MEASURED if all(c["basis"] == MEASURED for c in cells) else ESTIMATE
    return sum(c["value"] for c in cells), basis, []


def _ram(ix: dict) -> dict:
    mid, basis, missing = _sum_tier(ix, RAM_WHOLE_KEYS, "mid")
    lo, hi = _sum_tier(ix, RAM_WHOLE_KEYS, "min")[0], _sum_tier(ix, RAM_WHOLE_KEYS, "max")[0]
    stream = ix["ram_total"]["mid"]["value"]
    formula = "현재(전체 수신) RAM = " + " + ".join(RAM_WHOLE_KEYS) + " (중간 tier 값 합)"
    inputs = {k: ix[k]["mid"]["value"] for k in RAM_WHOLE_KEYS}
    if missing:
        inputs["사유"] = "구성 항목 데이터 대기: " + ", ".join(missing)
    head, _, unit = ("" if mid is None else _kb(mid)).partition(" ")
    return _card("ram", "RAM", "RAM", head or None, unit,
                 basis, "최소 %s ~ 최대 %s" % (_kb(lo), _kb(hi)),
                 "스트리밍 시 %s" % ("%s KB" % _fmt(stream, 0) if stream is not None else "대기"), formula, inputs)


def _flash(ix: dict) -> dict:
    c = ix["flash_ota"]
    mid = c["mid"]
    img = mid["inputs"].get("이미지 KB", {}).get("mid")
    return _card("flash", "Flash", "Flash", None if mid["value"] is None else _fmt(mid["value"] / KB, 1), "MB",
                 mid["basis"], "최소 %s ~ 최대 %s" % (_kb(_value(c, "min")), _kb(_value(c, "max"))),
                 "OTA 이중 뱅크 (이미지 %s x 2)" % _kb(img), mid["formula"], mid["inputs"])


def _mic(ix: dict) -> dict:
    rate, bits, ch, dyn, clip = ix["mic_rate"], ix["mic_bits"], ix["mic_channels"], ix["mic_dyn"], ix["mic_clip"]
    ok = rate["mid"]["value"] is not None and bits["mid"]["value"] is not None
    head = "%s kHz · %s bit" % (_fmt(rate["mid"]["value"] / 1000, 1), bits["mid"]["value"]) if ok else None
    line = "다이내믹 레인지 %s · %s ch" % (
        "%s dB" % _fmt(dyn["mid"]["value"]) if dyn["mid"]["value"] is not None else "대기", _fmt(ch["mid"]["value"], 0))
    if clip["mid"]["value"] is not None:
        line += " · 클립 %s%%" % _fmt(clip["mid"]["value"], 3)
    echo = ix["mic_echo"]["mid"]["value"]
    if echo is not None:
        line += " · 재생 중 +%s dB" % _fmt(echo)
    return _card("mic", "마이크", "마이크", head, "", rate["mid"]["basis"] if ok else WAITING, _range_text(dyn, "dB"),
                 line, rate["mid"]["formula"] + "; 동적범위: " + dyn["mid"]["formula"],
                 {**dyn["mid"]["inputs"], "채널": ch["mid"]["value"]})


def _speaker(ix: dict) -> dict:
    rates, length = ix["spk_rates"]["mid"], ix["spk_len"]
    head = " / ".join(_fmt(r / 1000, 2) for r in rates["value"]) if rates["value"] else None
    longest = length["mid"]["value"]
    line = "16 bit mono · 최장 답변 %s" % ("%s s" % _fmt(longest) if longest is not None else "대기")
    return _card("speaker", "스피커/DAC", "스피커/DAC", head, "kHz", rates["basis"], _range_text(length, "s"), line,
                 rates["formula"] + "; 답변 길이: " + length["mid"]["formula"], length["mid"]["inputs"])


def _network(ix: dict) -> dict:
    up, raw = ix["net_up"], ix["net_raw"]["mid"]["value"]
    mid = up["mid"]
    line = "원본 %s kbps · PoE 이더넷" % _fmt(raw if raw is not None else C.RAW_UPLINK_KBPS, 0)
    head = None if mid["value"] is None else _fmt(mid["value"], 0)
    return _card("network", "네트워크", "네트워크", head, "kbps 업링크", mid["basis"], _range_text(up, "kbps", 0), line,
                 mid["formula"], mid["inputs"])


def build_summary(groups: list[dict]) -> dict:
    ix = _index(groups)
    return {"cards": [_cpu(ix), _ram(ix), _flash(ix), _mic(ix), _speaker(ix), _network(ix)]}
