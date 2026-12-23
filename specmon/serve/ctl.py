"""`scripts/specmon.sh` 의 보조 — 기본 사이트 결정과 상태 요약(순수 함수 + 얇은 CLI).

담당: out/state.json 에서 이어받을 사이트 결정(없으면 office), 실행 중 서버의 /api/sites 응답을 사람이 읽는 줄로 요약.
담당하지 않음: 프로세스 기동·종료·pid·로그 회전(scripts/specmon.sh), 수집 자체(device 패키지).
사용: python -m specmon.serve.ctl sites <out_dir> | status <port> <pid> <uptime>
"""
from __future__ import annotations

import json
import sys
import urllib.request
from collections import Counter

from specmon import constants as C
from specmon.serve.run import STATE_FILE
from specmon.serve.state import StateFile

DEFAULT_SITE = "office"
FETCH_TIMEOUT_S = 3.0


def default_sites(out_dir: str) -> list[str]:
    """Sites that were collecting at the last shutdown, else the office site."""
    return StateFile(str(out_dir) + "/" + STATE_FILE).load() or [DEFAULT_SITE]


def _fmt_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024
    return ""


def _fmt_elapsed(sec: float) -> str:
    sec = int(sec)
    return "%dh%02dm" % (sec // 3600, sec % 3600 // 60)


def summarize_site(site: dict) -> list[str]:
    """Lines for one entry of /api/sites."""
    head = "%s: %s" % (site.get("site", "?"), "collecting" if site.get("running") else "stopped")
    lines = [head + (" - " + site["message"] if site.get("message") else "")]
    rec = site.get("recording") or {}
    if rec.get("active"):
        lines.append("  REC %s  elapsed %s  %s%s" % (rec.get("id", "?"), _fmt_elapsed(rec.get("elapsed_s", 0)),
                                                    _fmt_bytes(rec.get("size_bytes", 0)),
                                                    "  (resumed)" if rec.get("resumed") else ""))
    sources = site.get("sources") or []
    if sources:
        counts = Counter(s.get("state", "?") for s in sources)
        lines.append("  sources %d: %s" % (len(sources), ", ".join("%s %d" % kv for kv in counts.items())))
    if site.get("auth_failed"):
        lines.append("  ! " + C.AUTH_FAILED_MESSAGE)
    elif site.get("error"):
        lines.append("  ! " + str(site["error"]))
    return lines


def fetch_sites(port: int) -> list[dict]:
    with urllib.request.urlopen("http://127.0.0.1:%d/api/sites" % port, timeout=FETCH_TIMEOUT_S) as resp:
        return json.loads(resp.read().decode("utf-8"))


def status_report(port: int, pid: str, uptime: str) -> tuple[int, list[str]]:
    """(exit code, lines) for a managed server: its process is alive, so ask it for the site states."""
    lines = ["running   pid %s  uptime %s  http://127.0.0.1:%d" % (pid, uptime, port)]
    try:
        sites = fetch_sites(port)
    except (OSError, ValueError) as exc:
        return 1, lines + ["  ! process is alive but /api/sites failed: %s" % exc]
    for site in sites:
        lines.extend(summarize_site(site))
    return 0, lines


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] == "sites":
        print(" ".join(default_sites(argv[1])))
        return 0
    if len(argv) == 4 and argv[0] == "status":
        code, lines = status_report(int(argv[1]), argv[2], argv[3])
        print("\n".join(lines))
        return code
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
