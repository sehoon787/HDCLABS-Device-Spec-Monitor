"""로컬 UI 서버 — 127.0.0.1 전용 stdlib http.server.

담당: HTML 페이지와 JSON 엔드포인트(/api/sites, /api/discover, /api/state, /api/series, /api/states, /api/spec,
  /api/saves, /api/overview, /api/overlay, /api/spec_tiers, /api/spec_summary, /api/recording,
  POST /api/start|stop|save|debug|identity|recording/save, GET /saves/<이름>.zip).
담당하지 않음: 수집 로직(device.collector). 한 사이트가 닿지 않아도 다른 사이트는 정상 동작한다.
보안: loopback 바인드, Host 헤더 검사(DNS 리바인딩 방지), POST 는 X-Specmon 헤더 필요,
  zip 은 이름 검증 후 saves 폴더에서만 읽는다.
"""
from __future__ import annotations

import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional
from urllib.parse import parse_qs, unquote, urlparse

from specmon import constants as C
from specmon.report.spec_summary import build_summary
from specmon.serve.save import parse_time, safe_zip_path
from specmon.ui.page import PAGE

BIND_HOST = "127.0.0.1"
ALLOWED_HOSTS = ("127.0.0.1", "localhost")
MAX_BODY_BYTES = 4096
DEFAULT_RANGE_S = 600
RANGE_ENDPOINTS = ("/api/series", "/api/states", "/api/spec", "/api/overview", "/api/overlay", "/api/spec_tiers",
                   "/api/spec_summary")
SITE_RANGE = ("/api/overview", "/api/overlay")  # no device parameter: all devices of the site


class UiState:
    """Holds one collector per site; `factory(site_name)` builds it lazily. `on_change` runs after start/stop."""

    def __init__(self, site_names: list[str], factory: Callable[[str], object], default: str = "",
                 on_change: Optional[Callable[["UiState"], None]] = None, saves_dir: str = "saves") -> None:
        self.site_names = sorted(site_names, key=lambda n: n != default)  # default site first
        self._factory = factory
        self._collectors: dict[str, object] = {}
        self._on_change = on_change
        self.saves_dir = saves_dir

    def collector(self, name: str):
        if name not in self.site_names:
            raise KeyError(name)
        if name not in self._collectors:
            self._collectors[name] = self._factory(name)
        return self._collectors[name]

    def running_sites(self) -> list[str]:
        return [n for n, c in self._collectors.items() if c.status().get("running")]

    def sites(self) -> list[dict]:
        return [{**self.collector(n).status(), "site": n} for n in self.site_names]

    def discover(self, name: str) -> dict:
        col = self.collector(name)
        try:
            col.discover()
            return {"devices": col.devices(), "error": None}
        except Exception as exc:  # noqa: BLE001 - one unreachable box must not break the UI
            return {"devices": col.devices(), "error": "%s 접속/발견 실패: %s" % (name, exc)}

    def state(self, name: str, device: str) -> dict:
        col = self.collector(name)
        return {"status": col.status(), "snapshot": col.snapshot(device) if device else {}}

    def toggle(self, name: str, start: bool) -> dict:
        col = self.collector(name)
        (col.start if start else col.stop)()
        if self._on_change:
            self._on_change(self)
        return col.status()

    def close(self) -> None:
        for name in list(self._collectors):
            self._collectors[name].stop()


def make_handler(state: UiState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:  # no request logging
            return

        def _send(self, code: int, body: bytes, ctype: str, extra: Optional[dict] = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _host_ok(self) -> bool:
            return (self.headers.get("Host", "").rsplit(":", 1)[0]) in ALLOWED_HOSTS

        def _site(self, query: dict) -> Optional[str]:
            name = (query.get("site") or [""])[0]
            return name if name in state.site_names else None

        def _range(self, query: dict) -> tuple[float, float]:
            now = time.time()
            t1 = float((query.get("to") or [now])[0])
            span = float((query.get("range") or [DEFAULT_RANGE_S])[0])  # seconds, used when `from` is absent
            t0 = float((query.get("from") or [t1 - span])[0])
            return t0, t1

        def _download(self, path: str) -> None:
            zpath = safe_zip_path(state.saves_dir, unquote(path[len("/saves/"):]))
            if zpath is None:
                return self._json({"error": "not found"}, 404)
            self._send(200, zpath.read_bytes(), "application/zip",
                       {"Content-Disposition": 'attachment; filename="%s"' % zpath.name})

        def do_GET(self) -> None:  # noqa: N802
            if not self._host_ok():
                return self._json({"error": "bad host"}, 403)
            url = urlparse(self.path)
            query = parse_qs(url.query)
            if url.path == "/":
                return self._send(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            if url.path.startswith("/saves/"):
                return self._download(url.path)
            if url.path == "/api/sites":
                return self._json(state.sites())
            site = self._site(query)
            if site is None:
                return self._json({"error": "unknown site"}, 404)
            col = state.collector(site)
            if url.path == "/api/discover":
                return self._json(state.discover(site))
            if url.path == "/api/state":
                return self._json(state.state(site, (query.get("device") or [""])[0]))
            if url.path == "/api/saves":
                return self._json(col.saves())
            if url.path == "/api/recording":
                return self._json(col.recording_status())
            if url.path in RANGE_ENDPOINTS:
                try:
                    t0, t1 = self._range(query)
                except ValueError:
                    return self._json({"error": "bad range"}, 400)
                if url.path in SITE_RANGE:
                    return self._json((col.overview if url.path == "/api/overview" else col.overlay)(t0, t1))
                dev = (query.get("device") or [""])[0]
                if url.path == "/api/spec_tiers":
                    return self._json(col.spec_tiers(dev or "all", t0, t1))
                if url.path == "/api/spec_summary":
                    return self._json(build_summary(col.spec_tiers(dev or "all", t0, t1)["groups"]))
                fn = {"/api/series": col.series, "/api/states": col.states, "/api/spec": col.spec}[url.path]
                return self._json(fn(dev, t0, t1))
            return self._json({"error": "not found"}, 404)

        def _post_save(self, col) -> None:
            size = int(self.headers.get("Content-Length") or 0)
            if size > MAX_BODY_BYTES:
                return self._json({"error": "body too large"}, 413)
            try:
                body = json.loads(self.rfile.read(size) or b"{}")
                offset = col.site.log_utc_offset_hours
                t0, t1 = parse_time(str(body["from"]), offset), parse_time(str(body["to"]), offset)
                return self._json(col.save(t0, t1, str(body.get("label", ""))[:60]))
            except (KeyError, ValueError, FileExistsError) as exc:
                return self._json({"error": "저장 실패: %s" % exc}, 400)

        def _post_recording_save(self, col) -> None:
            size = int(self.headers.get("Content-Length") or 0)
            if size > MAX_BODY_BYTES:
                return self._json({"error": "body too large"}, 413)
            try:
                body = json.loads(self.rfile.read(size) or b"{}")
                return self._json(col.save_recording(str(body.get("label", ""))[:60]))
            except (ValueError, FileExistsError) as exc:
                return self._json({"error": "저장 실패: %s" % exc}, 400)

        def _post_identity(self, col, query: dict) -> None:
            ip, role = (query.get("ip") or [""])[0], (query.get("role") or [""])[0]
            dev = (query.get("device_id") or [""])[0]
            return self._json(col.set_identity(ip, role, dev))

        def do_POST(self) -> None:  # noqa: N802
            if not self._host_ok() or self.headers.get("X-Specmon") != "1":
                return self._json({"error": "forbidden"}, 403)
            url = urlparse(self.path)
            site = self._site(parse_qs(url.query))
            if site is None or url.path not in ("/api/start", "/api/stop", "/api/save", "/api/debug",
                                                  "/api/identity", "/api/recording/save", "/api/saves/zip"):
                return self._json({"error": "not found"}, 404)
            if url.path == "/api/debug":
                dev = (parse_qs(url.query).get("device") or [""])[0]
                return self._json(state.collector(site).enable_debug(dev))
            if url.path == "/api/identity":
                return self._post_identity(state.collector(site), parse_qs(url.query))
            if url.path == "/api/save":
                return self._post_save(state.collector(site))
            if url.path == "/api/recording/save":
                return self._post_recording_save(state.collector(site))
            if url.path == "/api/saves/zip":
                try:
                    return self._json(state.collector(site).make_zip((parse_qs(url.query).get("name") or [""])[0]))
                except ValueError as exc:
                    return self._json({"error": "zip 실패: %s" % exc}, 400)
            return self._json(state.toggle(site, url.path == "/api/start"))

    return Handler


def serve(state: UiState, port: int = C.LOCAL_UI_PORT) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((BIND_HOST, port), make_handler(state))
