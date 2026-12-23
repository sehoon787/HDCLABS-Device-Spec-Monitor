"""사이트 단위 수집기 — 소스(탭·ORC 로그·ops 폴·기기 adb)를 띄우고 건강 상태를 모은다.

담당: 소스 러너 구동/중지, 기기 발견 반복(새 기기 워커 추가·IP 별칭), 건강·디스크 상태 보고, UI 조회 위임.
담당하지 않음: 이벤트 저장·시계열(pipeline), 전송 세부(sshrun/tunnel/adb_probe/tap_stream). 비밀번호는 시작 때
  키체인에서 읽어 요청 객체 안에만 둔다.
"""
from __future__ import annotations

import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from specmon import constants as C
from specmon.config.sites import Site
from specmon.device import discover as D
from specmon.device import orc_registry as R
from specmon.device import tap_watchdog as W
from specmon.device.adb_probe import AdbProbe
from specmon.device.device_worker import DeviceWorker
from specmon.device.identity import IPV4_RE
from specmon.device.ops_poll import OpsPoller
from specmon.device.orc_follow import OrcFollower
from specmon.device.pipeline import SitePipeline
from specmon.device.remote_debug import ImapRequest, KeychainMissing, get_keychain_mdat, get_password
from specmon.device.sources import Health, SourceRunner
from specmon.device.sshrun import SshError, SshRunner
from specmon.device.tap_stream import TapStreamer
from specmon.device.tunnel import Tunnel
from specmon.serve import checkpoint, queries
from specmon.serve import save as saver
from specmon.serve.bgsave import SaveJob
from specmon.serve.recording import Recording

SPEAKER_TYPE = "speaker"

__all__ = ["DeviceWorker", "SiteCollector"]


class SiteCollector:
    def __init__(self, site: Site, out_dir: str, runner: Optional[SshRunner] = None,
                 password_fn: Optional[Callable[[], str]] = None, tunnel_factory: Callable = Tunnel,
                 probe_factory: Optional[Callable] = None, streamer_factory: Callable = TapStreamer,
                 clock: Callable[[], float] = time.time, saves_dir: str = "saves",
                 popen: Callable = subprocess.Popen, discover_delay_s: float = C.DISCOVER_INITIAL_DELAY_S,
                 mdat_fn: Optional[Callable[[], Optional[str]]] = None,
                 autosave_interval_s: float = C.AUTOSAVE_INTERVAL_S) -> None:
        self.site, self.out_dir, self.saves_dir = site, out_dir, saves_dir
        self.runner = runner or SshRunner(site.box)
        self._password_fn = password_fn or (lambda: get_password(site.keychain_service, site.account_id))
        self._mdat_fn = mdat_fn or (lambda: get_keychain_mdat(site.keychain_service, site.account_id))
        self._mdat: Optional[str] = None  # keychain item modification date seen when the request was built
        self._tunnel_f, self._streamer_f, self._clock, self._popen = tunnel_factory, streamer_factory, clock, popen
        self._probe_f = probe_factory or (lambda: AdbProbe(site.app_package))
        self._discover_delay_s = discover_delay_s
        self.pipeline = SitePipeline(site, out_dir)
        self.recording = Recording(self.pipeline.site_dir, self.pipeline.bytes_written, clock)
        self._autosave_interval_s = autosave_interval_s
        self.save_job = SaveJob()
        self.workers: dict[str, DeviceWorker] = {}
        self._worker_ips: set[str] = set()
        self._allowed_ips: set[str] = set()  # non-speaker devices the user explicitly chose for remote debug
        self._runners: list[SourceRunner] = []
        self._followers: list = []
        self._streamer: Optional[TapStreamer] = None
        self._tap_last_t = 0.0
        self._ops_seen: tuple[Optional[float], list] = (None, [])
        self._request: Optional[ImapRequest] = None
        self._lock = threading.Lock()
        self.running = False
        self.message = "대기 중"
        self.error: Optional[str] = None
        self._discovered: list[D.LabeledPeer] = []
        self._ops: list[dict] = []
        self._orc_rows: list[dict] = []  # last good ORC device-DB read; kept when a read fails
        for ip, e in self.pipeline.learned.active(self._clock()).items():  # hide stored ip rows before discovery runs
            self.pipeline.set_alias(ip, e.dev)

    # ---- discovery ------------------------------------------------------------------------------------------
    def discover(self) -> list[D.LabeledPeer]:
        peers = D.read_peers(self.runner, self.site)
        try:
            ops = D.read_ops_devices(self.runner, self.site)
        except SshError:
            ops = []
        self._ops = ops
        return self._label(peers)

    def _label(self, peers: list[D.Peer]) -> list[D.LabeledPeer]:
        """Merge identities (manual > register > log correlation > ops) and alias ip rows to their device id."""
        ident, now = self.pipeline.identity, self._clock()
        orc_db = R.resolve(self._orc_rows, R.online_ids(self._ops))
        for source, found in (("correlation", ident.correlated()), ("tts_burst", ident.tts_burst()),
                              ("orc_db", orc_db)):
            for ip, i in found.items():
                self.pipeline.learned.learn(ip, i.dev, i.room, i.device_type, source, now)
        live_keys = set(self.pipeline.live.devices())
        streaming = [p.ip for p in peers if p.ip in live_keys or self.pipeline.canon(p.ip) in live_keys]
        self._discovered = D.label_peers(peers, self.pipeline.live.label_events(), self._ops, ident.correlated(),
                                         self.pipeline.manual.entries(), ident.tts_burst(),
                                         self.pipeline.learned.active(now, streaming), orc_db)
        self.pipeline.learned.save_if_dirty()
        for p in self._discovered:
            if p.dev:
                self.pipeline.set_alias(p.ip, p.dev)
        return self._discovered

    # ---- sources --------------------------------------------------------------------------------------------
    def _tap_sink(self, health: Health) -> Callable[[dict], None]:
        sink = self.pipeline.sink("tap")

        def on_event(ev: dict) -> None:
            self._tap_last_t = self._clock()
            health.ok()  # tap health = data arriving, not merely the process being alive
            sink(ev)
        return on_event

    def _ops_sink(self) -> Callable[[dict], None]:
        sink = self.pipeline.sink("ops")

        def on_event(ev: dict) -> None:
            self._ops_seen = (self._clock(), ev.get("devices") or [])
            sink(ev)
        return on_event

    def _start_tap(self, health: Health) -> tuple[TapStreamer, str]:
        state = W.read_orc_state(self.runner, self.site)
        streamer = self._streamer_f(self.site, self.runner, None, self._tap_sink(health))
        self._streamer = streamer
        self._tap_last_t = self._clock()  # grace period: the new tap has had no time to see traffic yet
        streamer.start()
        return streamer, state[0] if state else ""

    def _tap_step(self, health: Health, stop: threading.Event) -> None:
        streamer, cid = self._start_tap(health)
        health.ok()
        last_restart = next_check = self._clock()
        try:
            while not stop.wait(1.0):
                if not streamer.alive():
                    raise SshError(streamer.error() or "tap exited (rc 0, 정상 만료 후 재시작)")
                now = self._clock()
                if now < next_check:
                    continue
                next_check = now + C.TAP_WATCH_INTERVAL_S
                state = W.read_orc_state(self.runner, self.site)
                live = W.ops_shows_live_device(self._ops_seen[0], self._ops_seen[1], now)
                why = W.restart_reason(state, cid, self._tap_last_t, live, now)
                if why is None or not W.restart_allowed(now, last_restart):
                    continue
                streamer.stop()  # only our own specmon-tap-live container
                old_cid = cid
                streamer, cid = self._start_tap(health)
                last_restart = self._clock()
                health.restarted(why.reason)
                self.pipeline.sink("tap")({"t": round(last_restart, 3), "kind": "meta", "event": why.event,
                                           "old_id": old_cid[:W.ID_PREFIX_LEN],
                                           "new_id": cid[:W.ID_PREFIX_LEN], "reason": why.reason})
        finally:
            if self._streamer is not None:
                self._streamer.stop()

    def _discover_step(self, health: Health, stop: threading.Event) -> None:
        stop.wait(self._discover_delay_s)  # let the tap see `register` first so peers get device ids
        while not stop.is_set():
            self._spawn_workers(self.discover())
            self._resume_if_keychain_changed()
            health.ok()
            stop.wait(C.DISCOVER_INTERVAL_S)

    def _orc_db_step(self, health: Health, stop: threading.Event) -> None:
        """Read-only read of the ORC device DB every discover interval; a failed read keeps the last good rows."""
        while not stop.is_set():
            try:
                self._orc_rows = R.read_rows(self.runner, self.site)
                health.ok()
            except SshError as exc:
                health.last_error, health.last_error_at = str(exc)[:300], self._clock()  # state turns "지연" by itself
            stop.wait(C.DISCOVER_INTERVAL_S)

    def _housekeeping_step(self, health: Health, stop: threading.Event) -> None:
        while not stop.is_set():
            self.pipeline.housekeeping()
            health.ok()
            stop.wait(C.HOUSEKEEPING_INTERVAL_S)

    def _autosave_step(self, health: Health, stop: threading.Event) -> None:
        health.ok()
        while not stop.wait(self._autosave_interval_s):
            self.autosave()
            health.ok()

    def _spawn_workers(self, peers: list[D.LabeledPeer]) -> None:
        with self._lock:
            for peer in peers:
                if peer.ip in self._worker_ips or self._request is None:
                    continue
                if peer.device_type != SPEAKER_TYPE and peer.ip not in self._allowed_ips:
                    continue  # remote debug only on speakers; never on the wallpad or an unidentified device
                worker = DeviceWorker(self.site, peer, self._request, self.runner, self.pipeline.sink("dev"),
                                      self._tunnel_f, self._probe_f, self._clock)
                self._worker_ips.add(peer.ip)
                self.workers[peer.dev or peer.ip] = worker
                worker.start()

    def _new_request(self) -> bool:
        try:
            password = self._password_fn()
        except KeychainMissing as exc:
            self.error = str(exc)
            return False
        self._request = ImapRequest(self.site.account_id, password, self.site.enable_duration, self.site.debug_port)
        self._mdat = self._mdat_fn()
        return True

    def _auth_failed_workers(self) -> list[DeviceWorker]:
        return [w for w in list(self.workers.values()) if w.auth_failed]

    def _resume_auth(self) -> None:
        """Re-read the keychain and let auth-failed workers try once more."""
        failed = self._auth_failed_workers()
        if failed and self._new_request():
            for w in failed:
                w.resume(self._request)

    def _resume_if_keychain_changed(self) -> None:
        if self._auth_failed_workers() and self._mdat_fn() != self._mdat:
            self._resume_auth()

    def start(self) -> None:
        if self.running:
            self.error = None
            self._resume_auth()  # pressing 수집 시작 again retries devices that rejected the password
            return
        self.error = None
        if not self._new_request():
            return
        orc = OrcFollower(self.site, self.pipeline.sink("orc"), self._popen)
        ops = OpsPoller(self.site, self._ops_sink(), self._popen)
        self._followers = [orc, ops]
        expect = {"tap": C.TAP_NO_EVENT_S, "ops": C.OPS_EXPECT_S, "orc_db": C.ORC_DB_EXPECT_S}
        self._runners = [SourceRunner(name, step, self._clock, expect_s=expect.get(name)) for name, step in (
            ("tap", self._tap_step), ("orc", orc.step), ("ops", ops.step),
            ("orc_db", self._orc_db_step), ("discover", self._discover_step), ("housekeeping", self._housekeeping_step),
            ("autosave", self._autosave_step))]
        self.recording.begin()  # an unfinished session on disk is resumed
        self._recover_checkpoints()
        for r in self._runners:
            r.start()
        self.running = True
        self.message = ""

    def stop(self) -> None:
        for r in self._runners:
            r.stop()
        for f in self._followers:
            f.close()
        for w in list(self.workers.values()):
            w.stop()
        for w in list(self.workers.values()):
            w.join(timeout=10)  # disable is sent from the worker thread on exit
        self.workers.clear()
        self._worker_ips.clear()
        self._runners, self._followers, self._streamer = [], [], None
        self.pipeline.flush()
        self.running = False
        self.message = "중지됨"
        self.autosave(C.CHECKPOINT_SHUTDOWN_BUDGET_S)  # light checkpoint only; the session stays until 저장 is pressed

    # ---- reporting ------------------------------------------------------------------------------------------
    def health(self) -> list[dict]:
        return [r.health.to_dict() for r in self._runners] + [
            {**w.health.to_dict(), "auth_failed": w.auth_failed} for w in self.workers.values()]

    def status(self) -> dict:
        health = self.health()
        auth_failed = bool(self._auth_failed_workers())
        failing = next((h["last_error"] for h in health if h["state"] == "재연결 중" and h["last_error"]), None)
        span = self.pipeline.db.time_span()
        if self.running:
            self.message = "수집 중(계속): 소스 %d개, 발견 기기 %d대 중 원격 디버그 %d대(speaker 만), 활성 %d분" % (
                len(self._runners), len(self._discovered), len(self.workers), self.site.enable_duration)
        return {"site": self.site.name, "box": self.site.box, "running": self.running, "message": self.message,
                "error": self.error or (C.AUTH_FAILED_MESSAGE if auth_failed else failing),
                "auth_failed": auth_failed, "sources": health, "disk": self.pipeline.disk.to_dict(),
                "since": span[0] if span else None, "recording": self.recording_status()}

    def devices(self) -> list[dict]:
        labels = D.device_labels(self._discovered)
        out = [{"key": p.dev or p.ip, "dev": p.dev, "room": p.room, "type": p.device_type, "label": label,
                "debug": p.ip in self._worker_ips, "source": p.source, "ip": p.ip,
                "tip": D.device_tip(p.dev, p.source)}
               for p, label in zip(self._discovered, labels)]
        known = {d["key"] for d in out} | self.pipeline.aliased_ips()  # an ip row merged into its device id is hidden
        for k in self.pipeline.db.devices():
            if k in known:
                continue
            room, dtype = self.pipeline.identity.dev_info(k)
            name = "%s / %s (%s)" % (room or "?", D.short_id(k), dtype or "?") if room or dtype else k
            out.append({"key": k, "dev": k, "room": room, "type": dtype, "label": name + " (기록)",
                        "source": "none", "ip": k if IPV4_RE.match(k) else None})
        return out

    def set_identity(self, ip: str, role: str, device_id: str) -> dict:
        """UI "역할 지정": persist the manual mapping, re-merge now, start/stop the remote-debug worker accordingly."""
        try:
            self.pipeline.manual.set(ip, role, device_id or None)
        except ValueError as exc:
            self.error = "역할 지정 실패: %s" % exc
            return self.status()
        self.error = None
        self._label([D.Peer(p.ip, 0) for p in self._discovered])
        with self._lock:
            for key, w in list(self.workers.items()):
                peer = next((p for p in self._discovered if p.ip == w.peer.ip), None)
                if peer and peer.device_type != SPEAKER_TYPE and peer.ip not in self._allowed_ips:
                    w.stop()  # re-roled away from speaker: never keep debugging it
                    del self.workers[key]
                    self._worker_ips.discard(peer.ip)
        if self.running:
            self._spawn_workers(self._discovered)
        return self.status()

    def enable_debug(self, key: str) -> dict:
        """The user explicitly picked a non-speaker device for remote debug."""
        peer = next((p for p in self._discovered if (p.dev or p.ip) == key), None)
        if peer is None:
            self.error = "알 수 없는 기기: %s" % key
        elif self.running:
            self._allowed_ips.add(peer.ip)
            self._spawn_workers([peer])
        else:
            self.error = "수집을 먼저 시작하세요"
        return self.status()

    def _health_by_key(self) -> dict[str, dict]:
        return {(w.peer.dev or w.peer.ip): {**w.health.to_dict(), "auth_failed": w.auth_failed}
                for w in self.workers.values()}

    def overview(self, t0: float, t1: float) -> dict:
        return queries.overview_payload(self.pipeline.db, self.devices(), self._health_by_key(), t0, t1, time.time())

    def overlay(self, t0: float, t1: float) -> dict:
        return queries.overlay_payload(self.pipeline.db, self.devices(), t0, t1)

    def snapshot(self, key: str) -> dict:
        peer = next((p for p in self._discovered if (p.dev or p.ip) == key), None)
        worker = next((w for w in self.workers.values() if peer and w.peer.ip == peer.ip), None)
        tap = self.pipeline.live.stats(key, *([peer.dev, peer.ip] if peer else []))
        return {"device": worker.view if worker else {}, "enable": worker.enable_log if worker else None,
                "device_error": worker.error if worker else None, "tap": tap}

    # ---- queries (read-only) --------------------------------------------------------------------------------
    def series(self, key: str, t0: float, t1: float) -> dict:
        return queries.series_payload(self.pipeline.db, key, t0, t1)

    def states(self, key: str, t0: float, t1: float) -> dict:
        return queries.states_payload(self.pipeline.db, key, t0, t1)

    def spec(self, key: str, t0: float, t1: float) -> dict:
        return queries.spec_payload(self.pipeline.db, key, t0, t1)

    def recording_status(self) -> dict:
        """Session status plus the background save (progress in bytes) while there is one."""
        job = self.save_job.status()
        return {**self.recording.status(), **({"save": job} if job else {})}

    def save(self, t0: float, t1: float, label: str) -> dict:
        """Save a range in the background: returns at once, progress is in `recording_status()["save"]`."""
        name = saver.check_save(self.saves_dir, self.site, t0, t1, label)
        self.save_job.start("save", name, lambda progress: saver.save_range(
            self.out_dir, self.saves_dir, self.site, self.pipeline.db, t0, t1, label, progress))
        return {"name": name, "saving": True}

    def make_zip(self, name: str) -> dict:
        bad = not name or name.startswith(".") or saver.SAFE_NAME.search(name)
        if bad or not (Path(self.saves_dir) / name / C.SAVE_META_FILE).is_file():
            raise ValueError("알 수 없는 저장: %s" % name)
        self.save_job.start("zip", name, lambda progress: saver.make_zip(self.saves_dir, name))
        return {"name": name, "saving": True}

    def spec_tiers(self, device: str, t0: float, t1: float) -> dict:
        keys = [d["key"] for d in self.devices()]
        freq = {k: (w.view or {}).get("freq_khz") for k, w in self.workers.items()}
        return queries.spec_tiers_payload(self.pipeline.db, device, keys, {k: v for k, v in freq.items() if v}, t0, t1)

    def _recover_checkpoints(self) -> None:
        try:
            checkpoint.recover(self.saves_dir, self.site.name)
            self.autosave()
        except OSError as exc:
            self.error = "체크포인트 복구 실패: %s" % exc

    def autosave(self, budget_s: Optional[float] = None) -> None:
        """Light checkpoint (manifest + report + series CSV; raw stays in out/), swapped in atomically."""
        rec = self.recording.current()
        if rec is None:
            return
        try:
            checkpoint.write_checkpoint(self.out_dir, self.saves_dir, self.site, self.pipeline.db, rec,
                                        self._clock(), budget_s)
            self.recording.checkpoint()
        except (ValueError, OSError) as exc:  # a failed checkpoint must not stop collection
            self.error = "자동 저장 실패: %s" % exc

    def save_recording(self, label: str) -> dict:
        """Finalize [session start, now] in the background, open the next session right away. The session's
        checkpoint is dropped only when the bundle is complete."""
        rec = self.recording.current()
        if rec is None:
            raise ValueError("열린 녹화 세션이 없습니다(수집 시작 필요)")
        label = label.strip() or datetime.fromtimestamp(rec["started_at"]).strftime("%Y-%m-%d %H:%M")
        t0, t1 = rec["started_at"], self._clock()
        name = saver.check_save(self.saves_dir, self.site, t0, t1, label)

        def run(progress: Callable[[int, int], None]) -> None:
            saver.save_range(self.out_dir, self.saves_dir, self.site, self.pipeline.db, t0, t1, label, progress)
            saver.remove_save(self.saves_dir, saver.autosave_name(self.site.name, rec["id"]))

        self.save_job.start("save", name, run)
        self.recording.restart()
        return {"name": name, "saving": True, "recording": self.recording_status()}

    def saves(self) -> list[dict]:
        return saver.list_saves(self.saves_dir, self.site.name)

    def close(self) -> None:
        self.stop()
        self.pipeline.close()
