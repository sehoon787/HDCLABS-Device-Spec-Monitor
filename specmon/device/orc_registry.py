"""ORC 기기 레지스트리(SQLite) 읽기 — 접속 IP 로 기기 정체를 식별하는 출처.

담당: 박스의 ORC 컨테이너 안에서 `DEVICE_REGISTRY_DB` 를 읽기 전용(`mode=ro`)으로 열어 `devices` 행을 JSON 으로
  받기, 행 -> ip 별 기기 정체(비활성 행 제외, 같은 ip 의 여러 행 중 현재 온라인 id 우선·없으면 최신 updated_at).
담당하지 않음: 우선순위 병합(discover.label_peers), 저장(learned), 주기 실행(collector). DB 에는 절대 쓰지 않는다.
"""
from __future__ import annotations

import json
import shlex
from dataclasses import dataclass
from typing import Iterable, Optional

from specmon import constants as C
from specmon.config.sites import Site
from specmon.device.identity import IPV4_RE
from specmon.device.sshrun import SshError, SshRunner

# Runs inside the ORC container (stdin). Read-only open; prints rows as JSON; the path itself is never printed.
READ_DB_PY = """\
import json, os, sqlite3
con = sqlite3.connect("file:" + os.environ["DEVICE_REGISTRY_DB"] + "?mode=ro", uri=True)
rows = con.execute("SELECT external_id, source, device_type, room_key, name, attrs, enabled, updated_at"
                   " FROM devices").fetchall()
print(json.dumps(rows))
"""
COLUMNS = ("external_id", "source", "device_type", "room_key", "name", "attrs", "enabled", "updated_at")


@dataclass(frozen=True)
class OrcIdent:
    dev: str
    device_type: Optional[str]
    room: Optional[str]
    name: Optional[str]
    source: str = "orc_db"


def read_rows(runner: SshRunner, site: Site) -> list[dict]:
    cmd = "docker exec -i %s python3 -" % shlex.quote(site.container)
    return parse_rows(runner.check(cmd, stdin=READ_DB_PY.encode()).decode("utf-8", "replace"))


def parse_rows(text: str) -> list[dict]:
    """JSON list of column tuples -> dicts (`ip` pulled out of the attrs JSON). Malformed input raises SshError."""
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise SshError("ORC registry returned non-JSON") from exc
    if not isinstance(raw, list):
        raise SshError("ORC registry returned a non-list")
    out = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != len(COLUMNS):
            continue
        row = dict(zip(COLUMNS, item))
        try:
            attrs = json.loads(row["attrs"]) if isinstance(row["attrs"], str) else row["attrs"]
        except ValueError:
            attrs = None
        row["ip"] = attrs.get("ip") if isinstance(attrs, dict) else None
        out.append(row)
    return out


def _updated(row: dict) -> float:
    v = row.get("updated_at")
    return float(v) if isinstance(v, (int, float)) else 0.0


def resolve(rows: Iterable[dict], online_ids: frozenset[str] = frozenset()) -> dict[str, OrcIdent]:
    """ip -> identity. Disabled rows and rows without a valid ip/id are ignored; among rows sharing an ip the one whose
    id is currently online wins, then the newest `updated_at`."""
    best: dict[str, dict] = {}
    for row in rows:
        ip, dev = row.get("ip"), row.get("external_id")
        if not (isinstance(ip, str) and IPV4_RE.match(ip) and isinstance(dev, str) and dev) or not row.get("enabled"):
            continue
        rank = (dev in online_ids, _updated(row))
        if ip not in best or rank > best[ip]["rank"]:
            best[ip] = {"rank": rank, "row": row}
    return {ip: OrcIdent(b["row"]["external_id"], b["row"].get("device_type") or None,
                         b["row"].get("room_key") or None, b["row"].get("name") or None)
            for ip, b in best.items()}


def online_ids(ops_devices: list[dict]) -> frozenset[str]:
    """Device ids /v1/ops/devices shows as currently connected (same rule as the series builder)."""
    return frozenset(d["device_id"] for d in ops_devices if d.get("device_id") and (
        d.get("last_seen_ago_s") is None or d["last_seen_ago_s"] <= C.DISCONNECT_LAST_SEEN_S))
