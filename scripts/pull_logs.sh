#!/bin/sh
# Save ORC container logs locally with IPv4 addresses masked.
# Usage: scripts/pull_logs.sh <ssh-alias> [since=1h] [out=out/orc.log]
set -eu

ALIAS="${1:?usage: $0 <ssh-alias> [since] [out]}"
SINCE="${2:-1h}"
OUT="${3:-out/orc.log}"
CONTAINER="aibox-orchestrator"

case "$ALIAS" in *[!A-Za-z0-9._@-]*) echo "invalid ssh alias" >&2; exit 2;; esac
case "$SINCE" in *[!A-Za-z0-9:.+-]*) echo "invalid --since value" >&2; exit 2;; esac

mkdir -p "$(dirname "$OUT")"
ssh "$ALIAS" "docker logs --since $SINCE $CONTAINER 2>&1" \
  | sed -E 's/([0-9]{1,3}\.){3}[0-9]{1,3}/x.x.x.x/g' > "$OUT"
echo "saved $OUT ($(wc -l < "$OUT") lines, IPv4 masked)" >&2
