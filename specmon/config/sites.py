"""사이트 설정 로더.

담당: sites.toml → 불변 Site 레코드. 비밀번호는 다루지 않는다.
담당하지 않음: 접속·키체인(device 패키지).
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from specmon import constants as C

DEFAULT_PATH = Path(__file__).with_name("sites.toml")


@dataclass(frozen=True)
class Site:
    name: str
    box: str
    orc_port: int = 8765
    imap_port: int = 11000
    debug_port: int = 15000
    enable_duration: int = 120  # minutes
    poll_interval_s: float = 5.0
    account_id: str = C.IMAP_ACCOUNT_DEFAULT
    keychain_service: str = C.KEYCHAIN_SERVICE_DEFAULT
    container: str = "aibox-orchestrator"
    app_package: str = ""  # empty = discover via `ps -A | grep -i wallpad`
    tap_duration_s: int = 86_400  # tap process hard stop; the collector restarts it
    tap_max_mb: int = 8_192
    log_utc_offset_hours: float = C.LOG_UTC_OFFSET_HOURS
    disk_cap_gb: float = 2.0
    devices: dict = field(default_factory=dict)  # manual ip -> {device_id?, role}; see identity.py


def load_sites(path: Optional[str] = None) -> dict[str, Site]:
    with open(path or DEFAULT_PATH, "rb") as fh:
        raw = tomllib.load(fh)
    return {name: Site(name=name, **cfg) for name, cfg in raw.get("sites", {}).items()}
