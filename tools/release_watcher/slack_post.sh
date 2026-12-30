#!/bin/bash
# Post the Slack mrkdwn file $1 through SLACK_WEBHOOK_URL, or with SLACK_BOT_TOKEN to SLACK_CHANNEL.
set -euo pipefail
payload=$(jq -Rs --arg ch "${SLACK_CHANNEL:-}" \
  '{text: ., unfurl_links: false} + (if $ch != "" then {channel: $ch} else {} end)' "$1")
if [[ -n "${SLACK_WEBHOOK_URL:-}" ]]; then
  curl -sSf -K - -H 'Content-Type: application/json' --data "$payload" -o /dev/null <<< "url = \"$SLACK_WEBHOOK_URL\""
else
  curl -sSf -K - -H 'Content-Type: application/json; charset=utf-8' --data "$payload" \
    <<< "url = \"https://slack.com/api/chat.postMessage\"
header = \"Authorization: Bearer ${SLACK_BOT_TOKEN:?set SLACK_WEBHOOK_URL or SLACK_BOT_TOKEN}\"" \
    | jq -e .ok > /dev/null
fi
