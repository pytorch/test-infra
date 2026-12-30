#!/bin/bash
# One watch cycle: post the daily digest when it is due, prepare the artifacts of ready steps once the branch is cut, then report new alarms.
# `run.sh digest` posts the digest now; `run.sh act [<release>:<step> ...]` prepares the artifacts of the ready steps now.
set -uo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
export RELWATCH_TOOLS="$HERE"
export RELWATCH_HOME="${RELWATCH_HOME:-$HOME/.release-watcher}"
mkdir -p "$RELWATCH_HOME" && cd "$RELWATCH_HOME" || exit 1
# shellcheck source=/dev/null
[[ -f config.env ]] && source ./config.env
GITHUB_TOKEN="${GITHUB_TOKEN:-${GH_TOKEN:-$(gh auth token 2>/dev/null)}}"
export GITHUB_TOKEN

log() { echo "$(date -u +%FT%TZ) $*" >> watcher.log; [[ -t 1 ]] && echo "$*"; }
notify() {
  if [[ -n "${NOTIFY_CMD:-}" ]]; then
    bash -c "$NOTIFY_CMD" notify "$1" >> watcher.log 2>&1
  else
    cat "$1"
  fi
}

mode="${1:-}"
[[ $# -gt 0 ]] && shift
today=$(date -u +%F)
if [[ "$mode" == digest || ( "$(date -u +%H%M)" -ge "${DIGEST_AFTER_UTC:-1415}" && "$(cat digest_last 2>/dev/null)" != "$today" ) ]]; then
  if [[ "${LIVE_CHECK:-1}" == 1 ]]; then
    python3 "$HERE/live.py" 2>>watcher.log || log "live check failed"
  fi
  if python3 -I "$HERE/digest.py" > digest.md 2>>watcher.log; then
    if notify "$PWD/digest.md"; then
      echo "$today" > digest_last; log "digest sent"
    else
      log "digest send failed"
    fi
  else
    log "digest failed"
  fi
  [[ "$mode" == digest ]] && exit 0
fi

if [[ "$mode" == act || ( "$mode" != digest && "${AUTO_ACT:-1}" == 1 ) ]]; then
  if python3 "$HERE/act.py" "$@" > act.md 2>>watcher.log; then
    [[ -s act.md ]] && { notify "$PWD/act.md" || log "act notify failed"; }
    log "act done"
  else
    log "act failed"
  fi
  [[ "$mode" == act ]] && exit 0
fi

if ! alarms=$(python3 -I "$HERE/check.py" 2>>watcher.log); then
  log "check failed"
  echo "Release watcher: the release check failed, see $RELWATCH_HOME/watcher.log" > report.md
elif [[ -z "$alarms" ]]; then
  log "no new alarms"; date -u +%FT%TZ > heartbeat; exit 0
else
  log "new alarms: $(echo "$alarms" | python3 -c 'import json,sys;print(", ".join(f"{a["version"]} {a["step"]} {a["kind"]}" for a in json.load(sys.stdin)["new"]))')"
  if [[ "${DIAGNOSE:-1}" == 1 ]] && command -v claude > /dev/null; then
    ghctx=$("$HERE/gh_context.sh" 2>&1 | head -c 8000)
    prompt="Use the release-watcher agent. These release portal alarms are new: $alarms
GitHub facts fetched for you (use them rather than calling the GitHub API, which may be unreachable from this session):
$ghctx

Diagnose each blocking or overdue step: what failed, the evidence link, and who owns it.
Reply in Slack markdown, under 25 lines, starting with one line per alarm."
    (cd "$HERE/../.." && timeout 1800 claude -p "$prompt" \
        --allowedTools "Task" "Read" "Grep" "Glob" "Bash(python3:*)" "Bash(curl:*)" \
        --disallowedTools "Edit" "Write" "NotebookEdit") > report.md 2>>watcher.log \
      || echo "Diagnosis failed; new alarms: $alarms" > report.md
  else
    echo "New release portal alarms: $alarms" > report.md
  fi
fi
notify "$PWD/report.md" || log "notify failed"
date -u +%FT%TZ > heartbeat
