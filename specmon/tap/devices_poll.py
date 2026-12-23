"""`/v1/ops/devices` 폴러 — 박스 호스트에서 python3 표준 라이브러리만으로 돈다.

담당: N 초마다 GET 해서 JSONL 로 남긴다(기기 id/방/유형/재생·뮤트 상태/last_seen).
담당하지 않음: 분석. 인증 값·헤더는 쓰지 않는다.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8765/v1/ops/devices"
REQUEST_TIMEOUT_S = 5.0


def poll_once(url: str) -> dict:
    now = time.time()
    try:
        with urllib.request.urlopen(url, timeout=REQUEST_TIMEOUT_S) as resp:
            devices = json.loads(resp.read().decode("utf-8"))
        return {"t": round(now, 3), "kind": "devices", "devices": devices}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"t": round(now, 3), "kind": "devices_error", "error": type(exc).__name__}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Poll /v1/ops/devices into JSONL")
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--interval-s", type=float, default=10.0)
    ap.add_argument("--duration-s", type=float, required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    end = time.time() + args.duration_s
    with open(args.out, "w", encoding="utf-8") as fh:
        while time.time() < end:
            fh.write(json.dumps(poll_once(args.url), ensure_ascii=False) + "\n")
            fh.flush()
            time.sleep(args.interval_s)
    return 0


if __name__ == "__main__":
    sys.exit(main())
