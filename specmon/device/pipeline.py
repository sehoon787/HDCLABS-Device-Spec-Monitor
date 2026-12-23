"""사이트 한 곳의 수집 파이프라인 — 원본 JSONL 저장 + 초 단위 시계열 + 라이브 통계를 한 곳에 모은다.

담당: 소스별 이벤트 수신(스레드 안전), 시간별 JSONL 기록, SeriesBuilder → SQLite, 디스크 상한 점검.
담당하지 않음: 소스 구동·재연결(collector/sources), 화면. 소스가 서로 다른 스레드에서 호출해도 한 락으로 직렬화한다.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from specmon import constants as C
from specmon.analyze.series import SeriesBuilder
from specmon.config.sites import Site
from specmon.device.identity import IdentityTracker, ManualIdentity
from specmon.device.learned import LearnedStore, observe_register, replay
from specmon.device.live import TapLive
from specmon.store.disk_guard import GB, DiskStatus, enforce_cap
from specmon.store.jsonl import HourlyJsonl
from specmon.store.tsdb import Tsdb

DB_NAME = "series.sqlite"


class SitePipeline:
    def __init__(self, site: Site, out_dir: str) -> None:
        self.site = site
        self.site_dir = Path(out_dir) / site.name
        self.site_dir.mkdir(parents=True, exist_ok=True)
        self._jsonl = {src: HourlyJsonl(out_dir, site.name, src, site.log_utc_offset_hours, mask=(src == "orc"))
                       for src in C.SOURCES}
        self.db = Tsdb(str(self.site_dir / DB_NAME))
        self.builder = SeriesBuilder(self.db.add, self.db.add_tts)
        self.live = TapLive()
        self.identity = IdentityTracker()
        self.manual = ManualIdentity(site.devices, str(self.site_dir / C.IDENTITY_FILE))
        self.learned = LearnedStore(str(self.site_dir / C.LEARNED_FILE))
        replay(self.learned, self.identity, out_dir, site.name, time.time(), site.log_utc_offset_hours)
        self.learned.save_if_dirty()
        self._lock = threading.Lock()
        self._deleted = 0
        self.disk = DiskStatus(0, int(site.disk_cap_gb * GB), 0, "")

    def ingest(self, source: str, ev: dict) -> None:
        with self._lock:
            self._jsonl[source].append(ev)
            self.builder.add(ev)
            if source == "tap":
                self.live.add(ev, self.builder.key_of(ev))
                self.identity.add_tap(ev)
                observe_register(self.learned, self.identity, ev)
            elif source == "orc":
                self.identity.add_orc(ev)

    def bytes_written(self) -> int:
        return sum(j.bytes_written for j in self._jsonl.values())

    def sink(self, source: str):
        return lambda ev: self.ingest(source, ev)

    def set_alias(self, ip: str, dev: str) -> None:
        with self._lock:
            self.builder.set_alias(ip, dev)

    def canon(self, key: str) -> str:
        with self._lock:
            return self.builder.canon(key)

    def aliased_ips(self) -> set[str]:
        with self._lock:
            return self.builder.aliased_ips()

    def housekeeping(self) -> DiskStatus:
        status = enforce_cap(str(self.site_dir), int(self.site.disk_cap_gb * GB), self._deleted)
        self._deleted += status.deleted_files
        self.disk = status
        return status

    def flush(self) -> None:
        with self._lock:
            self.builder.flush_all()
        self.learned.save_if_dirty()

    def close(self) -> None:
        self.flush()
        for j in self._jsonl.values():
            j.close()
        self.db.close()
