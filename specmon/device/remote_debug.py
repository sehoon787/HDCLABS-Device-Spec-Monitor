"""원격 디버그 원격 디버그 활성화.

담당: 요청 XML 생성(비밀번호는 repr/로그에 안 나옴), 키체인에서 런타임 읽기, 박스 경유 TLS 전송, 응답 요약,
  만료 전 주기 재활성화.
담당하지 않음: 터널·adb(tunnel.py, adb_probe.py). 요청 본문·응답 원문은 기록하지 않는다(길이와 result/err 만).
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field, replace
from typing import Callable, Optional
from xml.sax.saxutils import escape

from specmon import constants as C
from specmon.device.sshrun import SshError, SshRunner

IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
TEMPLATE = ('<request type="remote_debug" action="{action}" account="{account}" pw="{password}" '
            'duration="{duration}" port="{port}"/>')  # 실제 기기 요청 형식은 공개본에서 생략
RESULT_RE = re.compile(r'\bresult\s*=\s*"([^"]{0,16})"', re.I)


class KeychainMissing(RuntimeError):
    def __init__(self) -> None:
        super().__init__("키체인에 항목이 없습니다. 터미널에서 실행: " + C.KEYCHAIN_ADD_HINT)


def get_password(service: str, account: str, run: Callable = subprocess.run) -> str:
    try:
        proc = run(["security", "find-generic-password", "-s", service, "-a", account, "-w"],
                   capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise KeychainMissing() from exc
    value = proc.stdout.decode("utf-8", "replace").strip()
    if proc.returncode != 0 or not value:
        raise KeychainMissing()
    return value


MDAT_RE = re.compile(r'"mdat"<timedate>=\S+\s*(?:"([^"]*)")?')


def get_keychain_mdat(service: str, account: str, run: Callable = subprocess.run) -> Optional[str]:
    """Keychain item modification date (attributes only; never `-w`/`-g`, so no secret is read). None = unknown."""
    try:
        proc = run(["security", "find-generic-password", "-s", service, "-a", account],
                   capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    m = MDAT_RE.search(proc.stdout.decode("utf-8", "replace"))
    return (m.group(1) or m.group(0)) if m else None


@dataclass(frozen=True)
class ImapRequest:
    account: str
    password: str = field(repr=False)
    duration: int = 120  # MINUTES (device counts down every 60 s); a second enable during a countdown is a no-op
    port: int = 15000
    action: str = "enable"  # or "disable"

    def render(self) -> str:
        attr = {'"': "&quot;"}
        return TEMPLATE.format(action=self.action, account=escape(self.account, attr),
                               password=escape(self.password, attr), duration=self.duration, port=self.port)

    def __str__(self) -> str:
        return "ImapRequest(account=%r, duration=%d, port=%d, pw=***)" % (self.account, self.duration, self.port)


@dataclass(frozen=True)
class EnableResult:
    ip: str
    duration: int
    rc: int
    raw_len: int
    fields: dict

    @property
    def ok(self) -> bool:
        return self.rc == 0 and self.fields.get("result") == "ok"


def parse_response(raw: bytes) -> dict:
    """Reply is `<service type="reply" ... result="ok|fail"/>` (sender text is EUC-KR: decoded with replace)."""
    m = RESULT_RE.search(raw.decode("utf-8", "replace"))
    return {"result": m.group(1).lower()} if m else {}


def enable(runner: SshRunner, ip: str, request: ImapRequest, imap_port: int) -> EnableResult:
    if not IPV4_RE.match(ip):
        raise SshError("invalid device ip")
    cmd = "(cat; sleep %d) | openssl s_client -connect %s:%d -quiet" % (C.IMAP_RESPONSE_WAIT_S, ip, imap_port)
    res = runner.run(cmd, stdin=request.render().encode("utf-8"))  # payload via stdin only
    return EnableResult(ip, request.duration, res.rc, len(res.out), parse_response(res.out))


def disable(runner: SshRunner, ip: str, request: ImapRequest, imap_port: int) -> EnableResult:
    return enable(runner, ip, replace(request, action="disable"), imap_port)
