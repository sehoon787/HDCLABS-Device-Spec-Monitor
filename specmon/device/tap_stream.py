"""박스에서 탭을 스트리밍으로 구동 — 스크립트는 stdin 으로 넣고 JSONL 은 stdout 으로 받는다.

담당: `docker run -i ... python3 - --out /dev/stdout` 를 ssh 로 실행, 줄 단위로 파일 저장 + 콜백.
담당하지 않음: 집계(live.py). ORC 컨테이너는 건드리지 않는다(별도 탭 컨테이너만 만들고 지운다).
"""
from __future__ import annotations

import json
import shlex
import subprocess
import threading
from pathlib import Path
from typing import Callable, Optional

from specmon.config.sites import Site
from specmon.device.sshrun import SshError, SshRunner, ssh_argv

TAP_DIR = Path(__file__).resolve().parents[1] / "tap"
SIBLINGS = ("wsframes", "wsdeflate")  # modules ws_tap.py imports by bare name
TAP_CONTAINER = "specmon-tap-live"
FUTURE_LINE = "from __future__ import annotations\n"
MODULE_LOADER = "_m = types.ModuleType(%r)\nexec(compile(%r, %r, 'exec'), _m.__dict__)\nsys.modules[%r] = _m\n"


def build_bundle() -> bytes:
    """One stdin-runnable script: sibling modules are exec'd into sys.modules, then ws_tap.py itself."""
    head = FUTURE_LINE + "import sys, types\n"
    for name in SIBLINGS:
        src = (TAP_DIR / (name + ".py")).read_text(encoding="utf-8")
        head += MODULE_LOADER % (name, src, name, name)
    main = (TAP_DIR / "ws_tap.py").read_text(encoding="utf-8").replace(FUTURE_LINE, "", 1)
    return (head + main).encode("utf-8")


def docker_command(site: Site, image: str) -> str:
    return ("docker run --rm -i --no-healthcheck --name %s --net container:%s -e PYTHONDONTWRITEBYTECODE=1 "
            "--cap-add NET_RAW --cpus 0.5 --memory 256m "
            "--entrypoint python3 %s -B - --port %d --out /dev/stdout --duration-s %d --max-mb %d"
            % (TAP_CONTAINER, shlex.quote(site.container), shlex.quote(image), site.orc_port,
               site.tap_duration_s, site.tap_max_mb))


class TapStreamer:
    def __init__(self, site: Site, runner: SshRunner, out_path: Optional[str], on_event: Callable[[dict], None],
                 popen: Callable = subprocess.Popen) -> None:
        self.site, self._runner, self._out, self._on = site, runner, out_path, on_event
        self._popen = popen
        self._proc = None
        self.last_stderr = ""

    def start(self) -> None:
        try:  # a tap container left behind by a dropped ssh session would block the fixed name
            self._runner.run("docker rm -f %s" % TAP_CONTAINER, timeout=15)
        except SshError:
            pass
        image = self._runner.check("docker inspect -f '{{.Config.Image}}' %s" % shlex.quote(self.site.container))
        cmd = docker_command(self.site, image.decode().strip())
        self._proc = self._popen(ssh_argv(self.site.box, cmd), stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self._proc.stdin.write(build_bundle())
        self._proc.stdin.close()
        threading.Thread(target=self._read_out, daemon=True).start()
        threading.Thread(target=self._read_err, daemon=True).start()

    def _read_out(self) -> None:
        fh = open(self._out, "ab") if self._out else None  # no file when the pipeline stores the events
        try:
            for raw in self._proc.stdout:
                if fh:
                    fh.write(raw)
                    fh.flush()
                try:
                    self._on(json.loads(raw))
                except ValueError:
                    continue
        finally:
            if fh:
                fh.close()

    def _read_err(self) -> None:
        for raw in self._proc.stderr:
            self.last_stderr = raw.decode("utf-8", "replace").strip()[-200:]

    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
        try:
            self._runner.run("docker rm -f %s" % TAP_CONTAINER, timeout=15)  # only our own tap container
        except Exception:  # noqa: BLE001 - best effort cleanup
            pass

    def error(self) -> Optional[str]:
        if self._proc is not None and self._proc.poll() not in (None, 0):
            return "tap exited rc=%s: %s" % (self._proc.poll(), self.last_stderr)
        return None
