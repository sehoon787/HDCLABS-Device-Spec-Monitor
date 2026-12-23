"""기기 한 대의 adb 샘플러 워커 — 활성화(1회) → 터널 → 샘플링 루프, 끊기면 백오프 후 재연결.

담당: 원격 디버그를 세션 시작에 한 번만 켜고(카운트다운 중 재전송은 무효) 만료 뒤나 adb 연결 실패 때만 다시 켠다,
  중지할 때 disable 시도, 샘플을 sink 콜백으로 넘기기, 건강 상태 보고.
담당하지 않음: 저장·시계열(pipeline), 전송 세부(sshrun/tunnel/adb_probe).
  비밀번호는 요청 객체에만 있고 로그에 안 나간다.
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from specmon import constants as C
from specmon.analyze.device import derive_view
from specmon.config.sites import Site
from specmon.device import discover as D
from specmon.device.remote_debug import EnableResult, ImapRequest, disable, enable
from specmon.device.sampler import ProbeError
from specmon.device.sources import Backoff, Health
from specmon.device.sshrun import SshError, SshRunner

SECONDS_PER_MINUTE = 60
AUTH_WAIT_S = 0.5


class AuthFailed(Exception):
    """The device answered the enable request with result="fail" (wrong keychain password)."""


class DeviceWorker(threading.Thread):
    def __init__(self, site: Site, peer: D.LabeledPeer, request: ImapRequest, runner: SshRunner,
                 sink: Callable[[dict], None], tunnel_factory: Callable, probe_factory: Callable,
                 clock: Callable[[], float] = time.time, backoff: Optional[Backoff] = None) -> None:
        super().__init__(daemon=True)
        self.site, self.peer, self.request, self._runner = site, peer, request, runner
        self.key = peer.dev or peer.ip
        self._sink, self._tunnel_f, self._probe_f, self._clock = sink, tunnel_factory, probe_factory, clock
        self._stop_evt = threading.Event()
        self._backoff = backoff or Backoff()
        self.health = Health("adb:" + self.key, clock)
        self.view: dict = {}
        self.error: Optional[str] = None
        self.enable_log: Optional[dict] = None
        self._prev: Optional[dict] = None
        self._enabled_until = 0.0
        self.auth_failed = False

    def _enable(self) -> EnableResult:
        res = enable(self._runner, self.peer.ip, self.request, self.site.imap_port)
        self.enable_log = {"t": round(self._clock(), 1), "duration": res.duration, "ok": res.ok,
                           "raw_len": res.raw_len, "fields": res.fields}  # never the request body
        return res

    def _enable_checked(self) -> None:
        res = self._enable()
        if res.rc == 0 and res.fields.get("result") == "fail":
            raise AuthFailed()
        if not res.ok:
            raise SshError("enable failed rc=%d raw_len=%d %s" % (res.rc, res.raw_len, res.fields))
        self._enabled_until = self._clock() + self.site.enable_duration * SECONDS_PER_MINUTE

    def _connect(self, probe, port: int) -> None:
        """Enable once per countdown; re-send only after expiry or when adb connect fails (a second enable while
        the device countdown runs is a no-op)."""
        if self._clock() >= self._enabled_until:
            self._enable_checked()
        try:
            probe.connect(port)
        except ProbeError:
            self._enable_checked()
            probe.connect(port)

    def _emit(self, rec: dict) -> None:
        self._sink({**rec, "dev": self.key})

    def _session(self) -> None:
        probe = self._probe_f()
        with self._tunnel_f(self.site.box, self.peer.ip, self.site.debug_port) as tunnel:
            self._connect(probe, tunnel.local_port)
            self.error = None
            try:
                while not self._stop_evt.is_set():
                    rec, errors = probe.sample(self._clock())
                    self._emit(rec)
                    for err in errors:
                        self._emit(err)
                    self.view = derive_view(self._prev, rec)
                    self._prev = rec
                    self.health.ok()
                    self._backoff.reset()
                    self._stop_evt.wait(self.site.poll_interval_s)
            finally:
                probe.close()

    def run(self) -> None:
        while not self._stop_evt.is_set():
            try:
                self._session()
            except AuthFailed:
                self._hold_for_auth()
                continue
            except (SshError, ProbeError, OSError) as exc:
                self.error = str(exc)
                self.health.fail(self.error)
            self._stop_evt.wait(self._backoff.next())
        self._disable()

    def _hold_for_auth(self) -> None:
        """No retries with a password the device rejected: wait until `resume` (new keychain value / user restart)."""
        self.auth_failed = True
        self.error = C.AUTH_FAILED_MESSAGE
        self.health.fail(self.error)
        while self.auth_failed and not self._stop_evt.wait(AUTH_WAIT_S):
            pass

    def resume(self, request: ImapRequest) -> None:
        """Called with a freshly read request after the keychain item changed or the user pressed 수집 시작."""
        self.request = request
        self._enabled_until = 0.0
        self._backoff.reset()
        self.error = None
        self.auth_failed = False

    def _disable(self) -> None:
        if self._enabled_until <= 0:
            return
        try:
            disable(self._runner, self.peer.ip, self.request, self.site.imap_port)
        except (SshError, OSError):
            pass  # best effort; the device countdown expires on its own
        self._enabled_until = 0.0

    def stop(self) -> None:
        self._stop_evt.set()
        self.health.state = "중지"
