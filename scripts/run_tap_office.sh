#!/bin/sh
# Run the passive WS tap next to the running ORC container on a box and copy the JSONL back.
# Usage: scripts/run_tap_office.sh <ssh-alias> [duration_s=600] [out=out/tap.jsonl] [max_mb=256]
# Read-only toward ORC: never restarts/modifies it, never uses sudo. Needs docker access for the ssh user.
set -eu

ALIAS="${1:?usage: $0 <ssh-alias> [duration_s] [out] [max_mb]}"
DURATION="${2:-600}"
OUT="${3:-out/tap.jsonl}"
MAX_MB="${4:-256}"
CONTAINER="aibox-orchestrator"
HERE="$(cd "$(dirname "$0")/.." && pwd)"

case "$ALIAS" in *[!A-Za-z0-9._@-]*) echo "invalid ssh alias" >&2; exit 2;; esac
case "$DURATION$MAX_MB" in *[!0-9.]*) echo "duration/max_mb must be numeric" >&2; exit 2;; esac

IMAGE="$(ssh "$ALIAS" "docker inspect -f '{{.Config.Image}}' $CONTAINER")"
[ -n "$IMAGE" ] || { echo "ORC container not found" >&2; exit 1; }
echo "ORC image: $IMAGE" >&2

REMOTE_DIR="$(ssh "$ALIAS" 'mktemp -d /tmp/specmon-tap.XXXXXX')"
trap 'ssh "$ALIAS" "rm -rf $REMOTE_DIR" || true' EXIT
scp -q "$HERE/specmon/tap/ws_tap.py" "$HERE/specmon/tap/wsframes.py" "$HERE/specmon/tap/wsdeflate.py" \
  "$ALIAS:$REMOTE_DIR/"

# Runs as root inside the container namespace only for AF_PACKET; output is made world-readable so scp works.
ssh "$ALIAS" "docker run --rm --no-healthcheck --name specmon-tap --net container:$CONTAINER -e PYTHONDONTWRITEBYTECODE=1 --cap-add NET_RAW \
  --cpus 0.5 --memory 256m -v $REMOTE_DIR:/tap --entrypoint sh $IMAGE \
  -c 'python3 -B /tap/ws_tap.py --port 8765 --out /tap/tap.jsonl --duration-s $DURATION --max-mb $MAX_MB; chmod a+r /tap/tap.jsonl'"

mkdir -p "$(dirname "$OUT")"
scp -q "$ALIAS:$REMOTE_DIR/tap.jsonl" "$OUT"
echo "saved $OUT" >&2
