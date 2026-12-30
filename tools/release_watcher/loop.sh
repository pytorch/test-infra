#!/bin/bash
# Run run.sh every RELWATCH_INTERVAL seconds (default one hour).
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
export RELWATCH_HOME="${RELWATCH_HOME:-$HOME/.release-watcher}"
while true; do
  # shellcheck source=/dev/null
  [[ -f "$RELWATCH_HOME/config.env" ]] && source "$RELWATCH_HOME/config.env"
  if [[ "${AUTO_PULL:-0}" == 1 ]]; then
    git -C "$HERE/../.." pull -q --ff-only || echo "$(date -u +%FT%TZ) git pull failed" >> "$RELWATCH_HOME/watcher.log"
  fi
  "$HERE/run.sh"
  sleep "${RELWATCH_INTERVAL:-3600}"
done
