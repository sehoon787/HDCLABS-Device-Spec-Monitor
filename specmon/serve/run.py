"""`specmon serve` — UI 서버와 수집기를 한 프로세스에 띄운다.

담당: 설정 로드, 사이트별 수집기 생성, out/state.json 으로 수집 중이던 사이트 복원, 시그널(SIGTERM/Ctrl+C)에 정리.
담당하지 않음: 수집·저장·화면 구현(device, store, ui). 브라우저를 닫아도 이 프로세스가 살아 있는 한 수집은 계속된다.
"""
from __future__ import annotations

import signal
import sys
from pathlib import Path
from typing import Optional

from specmon.config.sites import load_sites
from specmon.device.collector import SiteCollector
from specmon.serve.state import StateFile
from specmon.ui.server import UiState, serve

STATE_FILE = "state.json"


def run_serve(site_names: list[str], port: int, out_dir: str, saves_dir: str, config: Optional[str],
              resume: bool = True) -> int:
    sites = load_sites(config)
    unknown = [n for n in site_names if n not in sites]
    if unknown:
        print("unknown site %r (have: %s)" % (unknown[0], ", ".join(sites)), file=sys.stderr)
        return 2
    state_file = StateFile(str(Path(out_dir) / STATE_FILE))
    state = UiState(list(sites), lambda name: SiteCollector(sites[name], out_dir, saves_dir=saves_dir),
                    default=site_names[0] if site_names else "", saves_dir=saves_dir,
                    on_change=lambda s: state_file.save(s.running_sites()))
    wanted = [n for n in dict.fromkeys([*(state_file.load() if resume else []), *site_names]) if n in sites]
    for name in wanted:
        state.toggle(name, True)
        print("collecting: %s" % name, file=sys.stderr)
    server = serve(state, port)
    signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    print("UI: http://127.0.0.1:%d  (Ctrl+C / SIGTERM to stop; collection resumes from %s)"
          % (port, state_file.path), file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        state.close()  # stops collectors without touching state.json, so the next start resumes them
    return 0
