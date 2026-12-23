import pytest

from specmon.analyze.device import classify_thread, derive_view, device_metrics
from specmon.device import parsers as P
from specmon.device.sampler import ProbeError, Sampler

STAT1 = "cpu  100 0 100 800 0 0 0 0 0 0\ncpu0 50 0 50 400 0 0 0 0\ncpu1 50 0 50 400 0 0 0 0\nintr 1\n"
STAT2 = "cpu  150 0 150 900 50 0 0 0 0 0\ncpu0 100 0 100 450 25 0 0 0\ncpu1 50 0 50 450 25 0 0 0\n"
TOYBOX_TOP = """Tasks: 300 total
  PID   TID %CPU   RES NAME
 1234  1234  12.0  120M com.example.wallpad
 1234  1250  30.5  120M AudioRecord_1
 1234  1260   5.0  120M OkHttp WebSocket
 1234  1270   2.0  120M MediaPlayer
  999   999   1.0   10M system_server
"""
CLASSIC_TOP = """  PID USER         PR  NI VIRT  RES  SHR S[%CPU] %MEM     TIME+ ARGS
 1234 u0_a12       10 -10 4.2G 120M  60M S  12.3   1.2   0:10.10 com.example.wallpad
  777 root         20   0 1.0G  10M   5M R   1.0   0.1   0:00.50 some daemon
"""
NETDEV = """Inter-|   Receive                                                |  Transmit
 face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo colls carrier compressed
    lo: 1000 10 0 0 0 0 0 0 1000 10 0 0 0 0 0 0
 wlan0: 5000 50 0 0 0 0 0 0 7000 40 0 0 0 0 0 0
"""
MEMINFO = "MemTotal:        2000000 kB\nMemFree:          100000 kB\nMemAvailable:     500000 kB\nBogus: 1 kB\n"
PS = "USER PID PPID VSZ RSS WCHAN ADDR S NAME\nu0_a12 1234 300 1 1 0 0 S com.example.wallpad\nroot 5 1 1 1 0 0 S init\n"
DUMPSYS_NEW = "App Summary\n  TOTAL PSS:   123456            TOTAL RSS:   200000\n"
DUMPSYS_OLD = "                  TOTAL   98765    90000    1000     0    5000\n"


def test_proc_stat_and_percent():
    a, b = P.parse_proc_stat(STAT1), P.parse_proc_stat(STAT2)
    assert a.total == P.CpuTimes(busy=200, total=1000) and len(a.cores) == 2
    assert P.cpu_percent(a.total, b.total) == pytest.approx(40.0, abs=0.01)  # 100 busy of 250 total
    assert P.parse_proc_stat("nonsense") is None


def test_loadavg_meminfo():
    assert P.parse_loadavg("0.5 1.25 2.0 1/300 999") == (0.5, 1.25, 2.0)
    assert P.parse_loadavg("") is None
    assert P.parse_meminfo(MEMINFO) == {"MemTotal": 2000000, "MemFree": 100000, "MemAvailable": 500000}


def test_top_toybox_and_classic():
    rows = P.parse_top(TOYBOX_TOP)
    assert [(r.tid, r.cpu, r.res_kb, r.name) for r in rows[:2]] == [
        (1234, 12.0, 120 * 1024, "com.example.wallpad"), (1250, 30.5, 120 * 1024, "AudioRecord_1")]
    assert rows[2].name == "OkHttp WebSocket"
    classic = P.parse_top(CLASSIC_TOP)
    assert classic[0].cpu == 12.3 and classic[0].pid == classic[0].tid == 1234
    assert classic[1].name == "some daemon"
    assert P.parse_top("garbage") == []


def test_misc_parsers():
    assert P.parse_ints("1500000\n1800000\n") == [1500000, 1800000]
    assert P.parse_thermal("45000\n38500\n") == [45.0, 38.5]
    assert P.parse_net_dev(NETDEV) == {"wlan0": (5000, 7000)}
    assert P.parse_pss_kb(DUMPSYS_NEW) == 123456 and P.parse_pss_kb(DUMPSYS_OLD) == 98765
    assert P.parse_ps_app(PS, "wallpad") == (1234, "com.example.wallpad")
    assert P.parse_ps_app(PS, "nothing") is None


def fake_shell(stat, drop=()):
    table = {
        "cat /proc/stat": stat, "cat /proc/loadavg": "0.1 0.2 0.3 1/1 1",
        "cat /proc/meminfo": MEMINFO, "top -b -n 1 -H -o PID,TID,%CPU,RES,NAME": TOYBOX_TOP,
        "cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq": "1200000\n1800000\n",
        "cat /sys/class/thermal/thermal_zone*/temp": "41000\n",
        "cat /proc/net/dev": NETDEV, "dumpsys meminfo com.example.wallpad": DUMPSYS_NEW,
    }

    def shell(cmd):
        if cmd.startswith("ps -A"):
            return PS
        if cmd in drop or cmd not in table:
            raise ProbeError("fail: " + cmd)
        return table[cmd]
    return shell


def test_sampler_records_and_survives_failures():
    s = Sampler(fake_shell(STAT1, drop=("cat /sys/class/thermal/thermal_zone*/temp",)))
    rec, errors = s.sample(100.0)
    assert rec["stat"]["total"] == [200, 1000] and rec["app"] == {"pkg": "com.example.wallpad", "pid": 1234,
                                                                   "pss_kb": 123456}
    assert rec["freq_khz"] == [1200000, 1800000] and "temp_c" not in rec
    assert [e["probe"] for e in errors] == ["temp_c"]
    rows = {r.name: r.ok for r in Sampler(fake_shell(STAT1)).check()}
    assert all(rows.values()), rows


def test_sampler_top_fallback():
    base = fake_shell(STAT1, drop=("top -b -n 1 -H -o PID,TID,%CPU,RES,NAME",))

    def shell(cmd):
        return CLASSIC_TOP if cmd == "top -n 1" else base(cmd)
    rec, _ = Sampler(shell).sample(1.0)
    assert rec["threads"][0]["cpu"] == 12.3


def test_view_and_metrics_cpu_and_threads():
    a, _ = Sampler(fake_shell(STAT1)).sample(100.0)
    b, _ = Sampler(fake_shell(STAT2)).sample(105.0)
    b["net"]["wlan0"] = [5000 + 62500, 7000 + 125000]
    view = derive_view(a, b)
    assert view["cpu_total_pct"] == pytest.approx(40.0, abs=0.01)
    assert len(view["cores_pct"]) == 2 and view["top_threads"][0]["name"] == "AudioRecord_1"
    assert view["app_cpu_top_pct"] == pytest.approx(49.5)
    assert view["net_kbps"]["wlan0"] == {"rx_kbps": 100.0, "tx_kbps": 200.0}
    m = device_metrics([a, b], [{"probe": "app"}])
    assert m["cpu_total_pct"]["mean"] == pytest.approx(40.0, abs=0.01) and m["ncores"] == 2
    assert m["app_cpu_by_class_top_pct"]["audio_capture"]["max"] == 30.5
    assert m["app_cpu_by_class_top_pct"]["websocket"]["max"] == 5.0
    assert m["app_cpu_by_class_top_pct"]["media_player"]["max"] == 2.0
    assert m["app_pss_kb"]["max"] == 123456 and m["freq_khz_max_seen"] == 1800000
    assert m["net_rx_kbps"]["mean"] == 100.0 and m["probe_errors"] == {"app": 1}
    assert classify_thread("main") == "other"


def test_report_device_section_labelled():
    from specmon.analyze.run import analyze
    from specmon.report.spec import build_report, render_markdown
    from tests.fixture import build

    a, _ = Sampler(fake_shell(STAT1)).sample(100.0)
    b, _ = Sampler(fake_shell(STAT2)).sample(105.0)
    for rec in (a, b):
        rec["dev"] = "tablet_a"
    ev, orc = build()
    rep = build_report(analyze(ev, orc, device_events=[a, b]))
    sec = next(s for s in rep["sections"] if s["id"] == "device")
    assert sec["rows"] and "MCU 환산 아님" in sec["title"]
    assert "MCU 환산 아님" in render_markdown(rep)
