#!/bin/sh
# specmon server control (macOS, sh).  Usage: scripts/specmon.sh start [site...] | stop | restart [site...] | status | logs | open
#   start    detached `python -m specmon serve`; no site given = resume sites from out/state.json, else office
#   stop     SIGTERM, wait up to 15 s for the graceful shutdown (light checkpoint); never SIGKILLs by itself
#   status   running?, pid, uptime, URL, sites, REC session, source health.  Exit 0 = running, 1 = not running
# Files: out/serve.pid, out/serve.log (rotated at start when > 20 MB, 3 kept).  Env: SPECMON_PORT (default 8780).
set -u

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT" || exit 1
PY="$ROOT/.venv/bin/python"
PORT="${SPECMON_PORT:-8780}"
URL="http://127.0.0.1:$PORT"
PIDFILE="out/serve.pid"
LOG="out/serve.log"
LOG_MAX_BYTES=$((20 * 1024 * 1024))
LOG_KEEP=3
STOP_WAIT_S=15

die() { echo "$*" >&2; exit 1; }

live_pid() {  # prints the pid when the pid file points at a live specmon process, else removes a stale file
    [ -f "$PIDFILE" ] || return 1
    pid="$(cat "$PIDFILE" 2>/dev/null)"
    case "$pid" in ''|*[!0-9]*) rm -f "$PIDFILE"; return 1;; esac
    if kill -0 "$pid" 2>/dev/null && ps -p "$pid" -o command= 2>/dev/null | grep -q specmon; then
        echo "$pid"
        return 0
    fi
    rm -f "$PIDFILE"
    return 1
}

port_owner() { lsof -nP -iTCP:"$PORT" -sTCP:LISTEN -t 2>/dev/null | head -n 1; }

rotate_log() {
    [ -f "$LOG" ] || return 0
    size="$(wc -c < "$LOG" | tr -d ' ')"
    [ "$size" -gt "$LOG_MAX_BYTES" ] || return 0
    i=$((LOG_KEEP - 1))
    rm -f "$LOG.$LOG_KEEP"
    while [ "$i" -ge 1 ]; do
        [ -f "$LOG.$i" ] && mv "$LOG.$i" "$LOG.$((i + 1))"
        i=$((i - 1))
    done
    mv "$LOG" "$LOG.1"
}

cmd_start() {
    [ -x "$PY" ] || die "missing $PY (python3 -m venv .venv && .venv/bin/pip install numpy)"
    if pid="$(live_pid)"; then die "already running (pid $pid, $URL). Use restart."; fi
    owner="$(port_owner)"
    [ -z "$owner" ] || die "port $PORT is in use by pid $owner (not started by this script). Stop it or set SPECMON_PORT."
    mkdir -p out
    sites="$*"
    [ -n "$sites" ] || sites="$("$PY" -m specmon.serve.ctl sites out)"
    rotate_log
    set -- --port "$PORT"
    for s in $sites; do set -- "$@" --site "$s"; done
    nohup "$PY" -u -m specmon serve "$@" >> "$LOG" 2>&1 < /dev/null &
    echo "$!" > "$PIDFILE"
    sleep 3
    live_pid > /dev/null || die "failed to start - see $LOG"
    echo "started pid $(cat "$PIDFILE")  sites: $sites"
    echo "UI: $URL   log: $LOG"
}

cmd_stop() {
    if ! pid="$(live_pid)"; then
        echo "not running (no live pid file)"
        owner="$(port_owner)"
        [ -z "$owner" ] || echo "note: port $PORT is held by pid $owner, which this script did not start"
        return 0
    fi
    kill -TERM "$pid"
    waited=0
    while kill -0 "$pid" 2>/dev/null; do
        if [ "$waited" -ge "$STOP_WAIT_S" ]; then
            echo "pid $pid still running after ${STOP_WAIT_S}s (checkpoint may be slow)." >&2
            echo "wait and run 'scripts/specmon.sh stop' again; as a last resort 'kill -9 $pid' loses the final checkpoint." >&2
            return 1
        fi
        sleep 1
        waited=$((waited + 1))
    done
    rm -f "$PIDFILE"
    echo "stopped (pid $pid, ${waited}s). Sites that were collecting resume on the next start."
    echo "reminder: the box-side tap container stops together with it."
}

cmd_status() {
    if ! pid="$(live_pid)"; then
        echo "not running  (no live pid file)"
        owner="$(port_owner)"
        [ -z "$owner" ] || echo "note: port $PORT is answering from pid $owner, which this script did not start"
        return 1
    fi
    uptime="$(ps -p "$pid" -o etime= | tr -d ' ')"
    "$PY" -m specmon.serve.ctl status "$PORT" "$pid" "$uptime"
}

case "${1:-}" in
    start) shift; cmd_start "$@";;
    stop) cmd_stop;;
    restart) shift; cmd_stop || exit 1; cmd_start "$@";;
    status) cmd_status;;
    logs) [ -f "$LOG" ] || die "no log yet ($LOG)"; exec tail -n 100 -f "$LOG";;
    open) open "$URL";;
    *) die "usage: $0 start [site...] | stop | restart [site...] | status | logs | open";;
esac
