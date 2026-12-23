"""이벤트 → 기기별 초 단위 시계열(상태 포함) 변환기.

담당: 탭·ORC 로그·ops 폴·단말 샘플을 받아 1 초 행(상태, 업링크 fps/kbps/gap/seq 손실/rms, 수신 kbps, CPU·스레드군·PSS·
  네트워크)을 만든다. 상태 우선순위 disconnected > tts_rx > tts_playing > muted > stream_idle.
  실시간(emit 지연 후 콜백)과 오프라인(flush_all) 모두 같은 코드를 쓴다.
담당하지 않음: 저장(store), 상태별 집계(states.py). 가정: play_tts 수신 구간은 constants.TTS_RX_WINDOW_S 고정,
  재생 구간은 [전송 시각, 전송 시각 + WAV 길이] 를 단말 playback_done 으로 앞당겨 닫는다.
"""
from __future__ import annotations

import heapq
import math
import re
from dataclasses import dataclass
from typing import Callable, Optional

from specmon import constants as C
from specmon.analyze.device import app_threads, classify_thread, cpu_pcts, net_rates_kbps

MAX_GAP_MS = 60_000.0  # a longer silence is a stream restart, not a jitter gap
IPV4_KEY = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")  # flow-keyed series (device id not learned yet)
RX_KINDS = ("audio", "relay", "binary")  # decoded downlink audio-like messages


@dataclass
class DevState:
    first_sec: int
    connected: bool = True
    muted_until: float = 0.0
    playing_until: float = 0.0
    rx_until: float = 0.0
    ops_muted: bool = False
    ops_playing: bool = False
    last_frame: float = -math.inf


def _new_bin() -> dict:
    return {"up_n": 0, "up_wire": 0, "rx_n": 0, "rx_wire": 0, "gap": None, "lost": 0, "rms": [], "wake": 0,
            "cols": {}}


class SeriesBuilder:
    def __init__(self, on_rows: Callable[[list[dict]], None], on_tts: Optional[Callable[[str, dict], None]] = None,
                 state_lag_s: float = C.STATE_LAG_S, emit_lag_s: float = C.EMIT_LAG_S) -> None:
        self._on_rows, self._on_tts = on_rows, on_tts
        self._state_lag, self._emit_lag = state_lag_s, emit_lag_s
        self._bins: dict[tuple[str, int], dict] = {}
        self._devs: dict[str, DevState] = {}
        self._heap: list = []
        self._n = 0
        self._flow_ip: dict[str, str] = {}
        self._flow_dev: dict[str, str] = {}
        self._alias: dict[str, str] = {}
        self._last_up: dict[str, tuple[float, Optional[int]]] = {}
        self._prev_sample: dict[str, dict] = {}
        self._emit_cursor: dict[str, int] = {}
        self._cursor: Optional[int] = None
        self._now = 0.0
        self._last_adv = -1

    # ---- identity -------------------------------------------------------------------------------------------
    def canon(self, key: str) -> str:
        return self._alias.get(key, key)

    def set_alias(self, ip: str, dev: str) -> None:
        """Discovery learned that `ip` is device `dev`: later rows use the device id."""
        self._alias[ip] = dev

    def _key(self, ev: dict) -> Optional[str]:
        flow = ev.get("flow")
        key = ev.get("dev") or self._flow_dev.get(flow) or self._flow_ip.get(flow)
        return self.canon(key) if key else None

    def aliased_ips(self) -> set[str]:
        return set(self._alias)

    def key_of(self, ev: dict) -> Optional[str]:
        """The series key (device id, else ip) this event is counted under."""
        return self._key(ev)

    # ---- ingestion ------------------------------------------------------------------------------------------
    def add(self, ev: dict) -> None:
        t = ev.get("t")
        if t is None:
            return
        kind = ev.get("kind")
        if kind == "flow_open" and ev.get("peer"):
            self._flow_ip[ev["flow"]] = ev["peer"].rsplit(":", 1)[0]
            self._push(t, "conn", self.canon(self._flow_ip[ev["flow"]]), True)
        elif kind == "text" and ev.get("type") == "register" and ev.get("flow") in self._flow_ip:
            self._learn(ev["flow"], ev.get("device_id") or ev.get("dev"), t)
        elif kind == "flow_close" and ev.get("cause") != "tap_stop" and self._key(ev):
            self._push(t, "conn", self._key(ev), False)
        elif kind in ("audio", "frame", "relay", "binary", "text"):
            self._tap_traffic(ev, t)
        elif kind == "orc":
            self._orc(ev, t)
        elif kind == "devices":
            self._ops(ev, t)
        elif kind == "devsample" and ev.get("dev"):
            self._sample(ev)
        self._tick(t)

    def _learn(self, flow: str, dev: Optional[str], t: float) -> None:
        if not dev:
            return
        self._flow_dev[flow] = dev
        ip = self._flow_ip.get(flow)
        if ip:
            self._alias[ip] = dev
        self._push(t, "conn", dev, True)

    def _push(self, t: float, what: str, dev: str, payload) -> None:
        self._n += 1
        heapq.heappush(self._heap, (t, self._n, what, dev, payload))

    def _bin(self, dev: str, t: float) -> dict:
        sec = int(t)
        if sec < self._emit_cursor.get(dev, -math.inf):
            return _new_bin()  # too late: that second is already written
        return self._bins.setdefault((dev, sec), _new_bin())

    def _tap_traffic(self, ev: dict, t: float) -> None:
        dev, kind, direction = self._key(ev), ev.get("kind"), ev.get("dir")
        if dev is None:
            return
        if kind == "text" and ev.get("type") == "play_tts" and direction == "down":
            wav = ev.get("wav") or {}
            dur = (wav.get("duration_ms") or 0) / 1000.0
            decoded = (wav.get("data_bytes") or 0) + C.WAV_HEADER_BYTES if wav else None
            rec = {"t": t, "wire_bytes": ev.get("wire_bytes"), "decoded_bytes": decoded,
                   "duration_ms": wav.get("duration_ms"), "sample_rate": wav.get("sample_rate")}
            if self._on_tts:
                self._on_tts(dev, rec)
            self._push(t, "play", dev, dur)
        elif kind == "text" and ev.get("type") == "playback_done" and direction == "up":
            self._push(t, "done", dev, None)
        elif kind == "text":
            self._push(t, "touch", dev, None)
        elif direction == "up" and (kind == "audio" and ev.get("msg_type") == C.MSG_STREAM
                                    or kind == "frame" and ev.get("opcode") == "binary"):
            self._uplink(dev, ev, t)
        elif direction == "down" and (kind in RX_KINDS or kind == "frame" and ev.get("opcode") == "binary"):
            b = self._bin(dev, t)
            b["rx_n"] += 1
            b["rx_wire"] += ev.get("wire_bytes", 0)

    def _uplink(self, dev: str, ev: dict, t: float) -> None:
        b = self._bin(dev, t)
        b["up_n"] += 1
        b["up_wire"] += ev.get("wire_bytes", 0)
        prev_t, prev_seq = self._last_up.get(dev, (None, None))
        if prev_t is not None and 0 < t - prev_t:
            gap = (t - prev_t) * 1000.0
            if gap <= MAX_GAP_MS:
                b["gap"] = max(b["gap"] or 0.0, gap)
        seq = ev.get("seq")
        if seq is not None and prev_seq is not None:
            delta = (seq - prev_seq) & 0xFFFFFFFF
            if 1 < delta <= C.SEQ_GAP_MAX:
                b["lost"] += delta - 1
        self._last_up[dev] = (t, seq if seq is not None else prev_seq)
        self._push(t, "frame", dev, None)
        if "rms_dbfs" in ev and ev["rms_dbfs"] > C.DIGITAL_SILENCE_DBFS:
            b["rms"].append(ev["rms_dbfs"])

    def _orc(self, ev: dict, t: float) -> None:
        dev, name = ev.get("dev"), ev.get("ev")
        if not dev:
            return
        dev = self.canon(dev)
        if name == "registered":
            self._push(t, "conn", dev, True)
        elif name in ("unregistered", "ws_closed"):
            self._push(t, "conn", dev, False)
        elif name == "muted":
            dur = ev.get("dur_ms", ev.get("duration_ms"))
            if isinstance(dur, (int, float)):
                self._push(t, "mute", dev, t + dur / 1000.0)
        elif name in C.WAKE_EVENTS:
            self._bin(dev, t)["wake"] = 1

    def _ops(self, ev: dict, t: float) -> None:
        for d in ev.get("devices") or []:
            dev = d.get("device_id")
            if not dev:
                continue
            seen = d.get("last_seen_ago_s")
            self._push(t, "ops", self.canon(dev), {
                "connected": seen is None or seen <= C.DISCONNECT_LAST_SEEN_S,
                "muted": bool(d.get("is_muted")), "playing": bool(d.get("is_playing_tts"))})

    def _sample(self, ev: dict) -> None:
        dev = self.canon(ev["dev"])
        prev, self._prev_sample[dev] = self._prev_sample.get(dev), ev
        cols: dict = {}
        threads = app_threads(ev) if ev.get("app") else []
        if threads:
            cols["cpu_app"] = sum(x["cpu"] for x in threads)
            for cls in ("audio_capture", "websocket", "media_player", "other"):
                cols["thr_" + {"audio_capture": "audio", "websocket": "ws", "media_player": "media",
                               "other": "other"}[cls]] = sum(x["cpu"] for x in threads
                                                             if classify_thread(x["name"]) == cls)
        if ev.get("app", {}).get("pss_kb"):
            cols["pss_kb"] = ev["app"]["pss_kb"]
        if prev is not None:
            pcts = cpu_pcts(prev, ev)
            if pcts:
                cols["cpu_total"] = pcts[0]
                cols["cores_busy"] = sum(1 for c in pcts[1] if c is not None and c > C.CORE_BUSY_PCT)
            rates = [r for i, r in net_rates_kbps(prev, ev).items() if i.startswith(C.NET_IFACE_PREFIXES)]
            if rates:
                cols["net_rx_kbps"] = sum(r["rx_kbps"] for r in rates)
                cols["net_tx_kbps"] = sum(r["tx_kbps"] for r in rates)
        t0 = max(prev["t"] if prev else ev["t"], ev["t"] - C.SAMPLE_FILL_MAX_S)
        for sec in range(int(t0), max(int(ev["t"]), int(t0) + 1)):
            self._bin(dev, sec)["cols"].update(cols)
        self._push(ev["t"], "touch", dev, None)

    # ---- state machine (time-ordered, behind the newest event) ------------------------------------------------
    def _state_of(self, dev: str, st: DevState, sec: int) -> tuple[str, int]:
        mid = sec + 0.5
        rx = mid < st.rx_until
        playing = rx or mid < st.playing_until or st.ops_playing
        if not st.connected and not (IPV4_KEY.match(dev) and mid - st.last_frame <= C.FLOW_FRAME_ALIVE_S):
            return C.STATE_DISCONNECTED, 0
        if rx:
            return C.STATE_TTS_RX, 1
        if playing:
            return C.STATE_TTS_PLAYING, 1
        if mid < st.muted_until or st.ops_muted:
            return C.STATE_MUTED, 0
        return C.STATE_IDLE, 0

    def _live_devs(self) -> list[tuple[str, DevState]]:
        return [(d, s) for d, s in self._devs.items() if d not in self._alias]

    def _snapshot_until(self, sec_end: int) -> None:
        if self._cursor is None:
            return
        if sec_end - self._cursor > C.MAX_CATCHUP_S:  # clock jump / first event of a long-dead stream: no back-fill
            self._cursor = sec_end
            return
        for sec in range(self._cursor, sec_end):
            for dev, st in self._live_devs():
                if st.first_sec <= sec:
                    b = self._bin(dev, sec)
                    b["state"], b["playing"] = self._state_of(dev, st, sec)
        self._cursor = max(self._cursor, sec_end)

    def _apply(self, t: float, what: str, dev: str, payload) -> None:
        dev = self.canon(dev)
        st = self._devs.get(dev)
        if st is None:
            st = self._devs[dev] = DevState(first_sec=int(t))
            self._emit_cursor.setdefault(dev, int(t))
        if what == "frame":
            st.last_frame = max(st.last_frame, t)
        elif what == "conn":
            st.connected = payload
        elif what == "play":
            st.rx_until = max(st.rx_until, t + C.TTS_RX_WINDOW_S)
            st.playing_until = max(st.playing_until, t + max(payload, 1.0))
        elif what == "done":
            if t < st.playing_until + C.PLAY_DONE_SLACK_S:
                st.playing_until = min(st.playing_until, t)
        elif what == "mute":
            st.muted_until = max(st.muted_until, payload)
        elif what == "ops":
            st.connected, st.ops_muted, st.ops_playing = payload["connected"], payload["muted"], payload["playing"]

    def _run_states(self, upto: float) -> None:
        while self._heap and self._heap[0][0] <= upto:
            t, _, what, dev, payload = heapq.heappop(self._heap)
            if self._cursor is None:
                self._cursor = int(t)
            self._snapshot_until(int(t))
            self._apply(t, what, dev, payload)
        self._snapshot_until(int(upto))

    # ---- emission ---------------------------------------------------------------------------------------------
    def _row(self, dev: str, sec: int) -> dict:
        b = self._bins.pop((dev, sec), None) or _new_bin()
        cols = b["cols"]
        row = {"t": sec, "dev": dev, "state": b.get("state", C.STATE_IDLE), "playing": b.get("playing", 0),
               "fps": b["up_n"], "wire_kbps": b["up_wire"] * 8 / 1000.0, "uplink_active": 1 if b["up_n"] else 0,
               "rx_fps": b["rx_n"], "rx_kbps": b["rx_wire"] * 8 / 1000.0, "gap_max_ms": b["gap"],
               "seq_lost": b["lost"], "wake": b["wake"],
               "rms_dbfs": sum(b["rms"]) / len(b["rms"]) if b["rms"] else None}
        for col in ("cpu_total", "cpu_app", "thr_audio", "thr_ws", "thr_media", "thr_other", "pss_kb",
                    "net_rx_kbps", "net_tx_kbps", "cores_busy"):
            row[col] = cols.get(col)
        return row

    def _emit(self, upto_sec: int) -> None:
        rows = []
        for dev, st in self._live_devs():
            start = self._emit_cursor.get(dev, st.first_sec)
            if upto_sec - start > C.MAX_CATCHUP_S:
                start = upto_sec
            for sec in range(start, upto_sec):
                rows.append(self._row(dev, sec))
            self._emit_cursor[dev] = max(start, upto_sec)
        if rows:
            self._on_rows(rows)

    def _tick(self, t: float) -> None:
        self._now = max(self._now, t)
        if int(self._now) == self._last_adv:
            return
        self._last_adv = int(self._now)
        self._run_states(self._now - self._state_lag)
        self._emit(int(self._now - self._emit_lag))

    def flush_all(self) -> None:
        """Offline use: process everything that is buffered and write every complete second."""
        end = self._now + 1.0
        self._run_states(end)
        self._emit(int(end))
