"""Synthetic tap/ORC event fixture with known answers."""
from __future__ import annotations

T0 = 1_000.0
FRAMES = 600
WIRE = 3224
PAYLOAD = 3200
SKIPPED_SEQ = (300, 301)


def audio(flow: str, dev: str, i: int, t: float, dev_ts: float, rms: float) -> dict:
    return {"t": t, "kind": "audio", "flow": flow, "dir": "up", "msg_type": 1, "seq": i,
            "dev_ts_ms": int(dev_ts), "payload_bytes": PAYLOAD, "wire_bytes": WIRE, "rms_dbfs": rms,
            "peak_dbfs": rms + 20, "clip_count": 3 if i == 5 else 0, "dc_offset": 0.001, "dev": dev}


def register(flow: str, dev: str, t: float, dtype: str = "speaker") -> dict:
    return {"t": t, "kind": "text", "flow": flow, "dir": "up", "type": "register", "wire_bytes": 150,
            "device_id": dev, "room_id": "meeting", "device_type": dtype, "firmware_version": "1.0"}


def tts(flow: str, t: float, text: str, wire: int, data_bytes: int, dur_ms: float) -> dict:
    return {"t": t, "kind": "text", "flow": flow, "dir": "down", "type": "play_tts", "wire_bytes": wire,
            "text": text, "audio_b64_len": wire - 100,
            "wav": {"sample_rate": 22050, "channels": 1, "bits": 16, "data_bytes": data_bytes,
                    "duration_ms": dur_ms}}


def done(flow: str, t: float) -> dict:
    return {"t": t, "kind": "text", "flow": flow, "dir": "up", "type": "playback_done", "wire_bytes": 30}


def build() -> tuple[list[dict], list[dict]]:
    ev = [{"t": T0, "kind": "meta", "event": "tap_start"}, {"t": T0 + 100, "kind": "meta", "event": "tap_stop",
                                                             "stats": {"packets": 1}}]
    ev += [{"t": T0, "kind": "flow_open", "flow": "f-a"}, register("f-a", "tablet_a", T0 + 0.01)]
    ev += [{"t": T0, "kind": "flow_open", "flow": "f-b"}, register("f-b", "tablet_b", T0 + 0.01)]
    for i in range(FRAMES):
        if i in SKIPPED_SEQ:
            continue
        t = T0 + 0.1 * i
        rms = -60.0 + (i % 20)
        ev.append(audio("f-a", "tablet_a", i, t, 5000 + i * 100, rms))
        ev.append(audio("f-b", "tablet_b", i, t, 5000 + i * 100.05, rms))
    ev.append({"t": T0 + 60, "kind": "flow_close", "flow": "f-a", "cause": "fin"})
    ev += [{"t": T0 + 65, "kind": "flow_open", "flow": "f-a2"}, register("f-a2", "tablet_a", T0 + 65.01)]
    ev += [audio("f-a2", "tablet_a", 1000 + i, T0 + 65.1 + 0.1 * i, 9000 + i * 100, -55.0) for i in range(20)]
    ev += [tts("f-a", T0 + 10, "첫번째", 60_000, 44_100, 1000.0), done("f-a", T0 + 11.2),
           tts("f-a", T0 + 30, "두번째", 120_000, 88_200, 2000.0), done("f-a", T0 + 32.3)]
    ev += [{"t": T0 + 5, "kind": "flow_open", "flow": "f-z"},
           tts("f-z", T0 + 40, "무등록", 1000, 400, 9.0)]  # no register: needs ORC join
    orc = [
        {"kind": "orc", "ev": "tts", "t": T0 + 10.05, "dev": "tablet_a", "text": "첫번째"},
        {"kind": "orc", "ev": "playback_done", "t": T0 + 11.25, "dev": "tablet_a", "remaining_ms": -50},
        {"kind": "orc", "ev": "tts", "t": T0 + 40.0, "dev": "tablet_z", "text": "무등록"},
        {"kind": "orc", "ev": "ws_closed", "t": T0 + 60.0, "dev": "tablet_a", "cause": "disconnect", "code": 1005},
    ]
    return ev, orc
