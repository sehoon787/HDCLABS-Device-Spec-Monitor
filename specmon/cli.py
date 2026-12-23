"""`python -m specmon` 명령줄.

담당: parse-logs / analyze / report / serve / save 등 서브커맨드 연결.
담당하지 않음: 실제 계산(collect·analyze·report 패키지).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Optional

from specmon import constants as C
from specmon.analyze.run import analyze
from specmon.analyze.stats import read_jsonl
from specmon.collect.orc_logs import parse_lines
from specmon.report.spec import write_report


def _parse_logs(args) -> int:
    with open(args.input, encoding="utf-8", errors="replace") as fh:
        events = list(parse_lines(fh, args.utc_offset_hours))
    with open(args.out, "w", encoding="utf-8") as out:
        for e in events:
            out.write(json.dumps(e, ensure_ascii=False) + "\n")
    print("parsed %d events -> %s" % (len(events), args.out), file=sys.stderr)
    return 0


def _analyze(args) -> int:
    orc = read_jsonl(args.orc) if args.orc else []
    device = [e for path in args.device for e in read_jsonl(path)]
    result = analyze(read_jsonl(args.tap), orc, args.utc_offset_hours, device)
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    print("analysis -> %s (devices=%s)" % (args.out, result["meta"].get("devices")), file=sys.stderr)
    return 0


def _report(args) -> int:
    with open(args.analysis, encoding="utf-8") as fh:
        analysis = json.load(fh)
    jpath, mpath = write_report(analysis, args.out_dir)
    print("report -> %s, %s" % (jpath, mpath), file=sys.stderr)
    return 0


def _ui(args) -> int:
    from specmon.serve.run import run_serve

    return run_serve([args.site], args.port, args.out_dir, args.saves_dir, args.config, resume=False)


def _serve(args) -> int:
    from specmon.serve.run import run_serve

    return run_serve(args.site or [], args.port, args.out_dir, args.saves_dir, args.config)


def _save(args) -> int:
    from specmon.config.sites import load_sites
    from specmon.serve.save import parse_time, save_range
    from specmon.store.tsdb import Tsdb

    site = load_sites(args.config)[args.site]
    off = site.log_utc_offset_hours
    db = Tsdb(str(Path(args.out_dir) / site.name / "series.sqlite"))
    try:
        res = save_range(args.out_dir, args.saves_dir, site, db, parse_time(args.t_from, off),
                         parse_time(args.t_to, off), args.label)
    except (ValueError, FileExistsError) as exc:
        print("save failed: %s" % exc, file=sys.stderr)
        return 2
    finally:
        db.close()
    print("saved %s (devices: %s)" % (res["dir"], ", ".join(res["devices"]) or "-"), file=sys.stderr)
    return 0


def _discover(args) -> int:
    from specmon.config.sites import load_sites
    from specmon.device.collector import SiteCollector

    col = SiteCollector(load_sites(args.config)[args.site], "out")
    for peer in col.discover():
        print("%s dev=%s room=%s type=%s source=%s" % (peer.ip, peer.dev, peer.room, peer.device_type, peer.source))
    return 0


def _probe_check(args) -> int:
    from specmon.config.sites import load_sites
    from specmon.device import discover as D
    from specmon.device.adb_probe import AdbProbe
    from specmon.device.remote_debug import ImapRequest, KeychainMissing, enable, get_password
    from specmon.device.sshrun import SshError, SshRunner
    from specmon.device.tunnel import Tunnel

    site = load_sites(args.config)[args.site]
    runner = SshRunner(site.box)
    try:
        password = get_password(site.keychain_service, site.account_id)
        ip = args.ip or D.read_peers(runner, site)[0].ip
        res = enable(runner, ip, ImapRequest(site.account_id, password, site.enable_duration, site.debug_port),
                     site.imap_port)
        print("enable: ok=%s rc=%d raw_len=%d fields=%s duration=%s min"
              % (res.ok, res.rc, res.raw_len, res.fields, res.duration))
        with Tunnel(site.box, ip, site.debug_port) as tunnel:
            probe = AdbProbe(site.app_package)
            probe.connect(tunnel.local_port)
            for row in probe.check():
                print("%-12s %s  %s" % (row.name, "OK  " if row.ok else "FAIL", row.detail))
            probe.close()
    except KeychainMissing as exc:
        print(exc, file=sys.stderr)
        return 3
    except (SshError, IndexError, RuntimeError, OSError) as exc:
        print("probe-check failed: %s" % exc, file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="specmon")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("parse-logs", help="docker logs text -> JSONL")
    p.add_argument("--in", dest="input", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--utc-offset-hours", type=float, default=C.LOG_UTC_OFFSET_HOURS)
    p.set_defaults(func=_parse_logs)
    a = sub.add_parser("analyze", help="tap JSONL (+ ORC JSONL) -> analysis.json")
    a.add_argument("--tap", required=True)
    a.add_argument("--orc")
    a.add_argument("--device", nargs="*", default=[], help="devsamples-*.jsonl files from the device probe")
    a.add_argument("--out", required=True)
    a.add_argument("--utc-offset-hours", type=float, default=C.LOG_UTC_OFFSET_HOURS)
    a.set_defaults(func=_analyze)
    r = sub.add_parser("report", help="analysis.json -> report.json + report.md")
    r.add_argument("--analysis", required=True)
    r.add_argument("--out-dir", required=True)
    r.set_defaults(func=_report)
    for name, fn, helptext in (("ui", _ui, "local UI (127.0.0.1)"), ("probe-check", _probe_check,
                                "enable + connect + run each device command once"),
                               ("discover", _discover, "list device peers on a site box")):
        sp = sub.add_parser(name, help=helptext)
        sp.add_argument("--site", required=True)
        sp.add_argument("--config")
        if name == "ui":
            sp.add_argument("--port", type=int, default=C.LOCAL_UI_PORT)
            sp.add_argument("--out-dir", default="out")
            sp.add_argument("--saves-dir", default="saves")
        if name == "probe-check":
            sp.add_argument("--ip", help="device ip (default: first discovered peer)")
        sp.set_defaults(func=fn)
    sv = sub.add_parser("serve", help="long-running UI + collectors (resumes sites from out/state.json)")
    sv.add_argument("--site", action="append", help="site to start collecting (repeatable)")
    sv.add_argument("--config")
    sv.add_argument("--port", type=int, default=C.LOCAL_UI_PORT)
    sv.add_argument("--out-dir", default="out")
    sv.add_argument("--saves-dir", default="saves")
    sv.set_defaults(func=_serve)
    sa = sub.add_parser("save", help="save a time range (raw slices, CSV, report, zip) under saves/")
    sa.add_argument("--site", required=True)
    sa.add_argument("--from", dest="t_from", required=True, help="epoch or YYYY-MM-DDTHH:MM[:SS] (site local time)")
    sa.add_argument("--to", dest="t_to", required=True)
    sa.add_argument("--label", default="")
    sa.add_argument("--config")
    sa.add_argument("--out-dir", default="out")
    sa.add_argument("--saves-dir", default="saves")
    sa.set_defaults(func=_save)
    return ap


def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)
