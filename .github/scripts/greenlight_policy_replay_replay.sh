#!/usr/bin/env bash
# Run from tools/ by the replay job of .github/workflows/greenlight-policy-replay.yml, whose job and step env it reads:
# installs Claude Code, then replays one arm and replicate.
# TARGET_REPO is empty for a push replay of a test-infra change; for a dispatched replay of a repo's SKILL.md
# (test-infra's own included), each arm runs test-infra's policy at BASE_POLICY_SHA/HEAD_POLICY_SHA with that
# repo's .github/greenlight/SKILL.md at SKILL_BASE_SHA/SKILL_HEAD_SHA.
set -euo pipefail
case "$ARM" in
  base) policy_sha=$BASE_POLICY_SHA skill_sha=${SKILL_BASE_SHA:-} ;;
  change) policy_sha=$HEAD_POLICY_SHA skill_sha=${SKILL_HEAD_SHA:-} ;;
  *) policy_sha='' skill_sha='' ;;
esac
[[ "$policy_sha" =~ ^[0-9a-f]{40}$ ]] || { echo "invalid policy commit for arm '$ARM': '$policy_sha'" >&2; exit 1; }
repo_args=()
if [ -n "${TARGET_REPO:-}" ]; then
  [[ "$TARGET_REPO" =~ ^pytorch/[A-Za-z0-9._-]+$ ]] || { echo "invalid target repo: '$TARGET_REPO'" >&2; exit 1; }
  [[ "$skill_sha" =~ ^[0-9a-f]{40}$ && "$TRUSTED_SKILLS_SHA" =~ ^[0-9a-f]{40}$ ]] ||
    { echo "invalid skill commits for arm '$ARM': '$skill_sha', '$TRUSTED_SKILLS_SHA'" >&2; exit 1; }
  [[ "$SKILL_PR" =~ ^[1-9][0-9]*$ ]] || { echo "invalid pull request number: '$SKILL_PR'" >&2; exit 1; }
  repo_args=(--repo "$TARGET_REPO" --skill-ref "$skill_sha" --skill-pr "$SKILL_PR" --trusted-skills-ref "$TRUSTED_SKILLS_SHA")
fi
installer="$RUNNER_TEMP/claude-install.sh"
for attempt in 1 2 3; do
  curl -fsSL --max-time 60 -o "$installer" https://claude.ai/install.sh &&
    timeout -k 10 300 bash "$installer" "$CLAUDE_CODE_VERSION" && break
  [ "$attempt" -lt 3 ] || { echo "could not install Claude Code $CLAUDE_CODE_VERSION in 3 attempts" >&2; exit 1; }
  sleep 5
done
# The harness gives the reviewer a fixed PATH that has no ~/.local/bin.
sudo ln -sf "$HOME/.local/bin/claude" /usr/local/bin/claude
version=$(/usr/local/bin/claude --version)
[[ "$version" == "$CLAUDE_CODE_VERSION "* ]] ||
  { echo "/usr/local/bin/claude reports '$version', expected $CLAUDE_CODE_VERSION" >&2; exit 1; }
echo "Installed Claude Code $version"

session="greenlight-policy-replay-$GITHUB_RUN_ID-$ARM-$REPLICATE"
[[ "$session" =~ ^[A-Za-z0-9_+=,.@-]{2,64}$ ]] || { echo "invalid role session name: '$session'" >&2; exit 1; }
out="$RUNNER_TEMP/greenlight-replay-out"
mkdir -p "$out" "$HOME/.aws"
chmod 700 "$HOME/.aws"

# Each secret goes to the runner's log masker before anything uses it, as
# configure-aws-credentials does; a value the workflow-command format would alter
# (%, CR, LF) is refused, not half-masked. Never print a secret; never set -x.
mask() {
  local value
  for value in "$@"; do
    [[ -n "$value" && "$value" != *[%$'\r\n']* ]] || return 1
    echo "::add-mask::$value"
  done
}
write_credentials() {
  local token response key secret session_token staged
  token=$(curl -sSf --max-time 60 \
    -H "Authorization: bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
    "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=sts.amazonaws.com" | jq -er .value) || return 1
  mask "$token" || return 1
  response=$(aws sts assume-role-with-web-identity \
    --region "$AWS_REGION" \
    --role-arn "$BEDROCK_ROLE_ARN" \
    --role-session-name "$session" \
    --web-identity-token "$token" \
    --duration-seconds 3600 \
    --output json) || return 1
  key=$(jq -er '.Credentials.AccessKeyId | strings' <<<"$response") || return 1
  secret=$(jq -er '.Credentials.SecretAccessKey | strings' <<<"$response") || return 1
  session_token=$(jq -er '.Credentials.SessionToken | strings' <<<"$response") || return 1
  mask "$key" "$secret" "$session_token" || return 1
  staged=$(mktemp "$HOME/.aws/credentials.XXXXXX") || return 1
  printf '[default]\naws_access_key_id = %s\naws_secret_access_key = %s\naws_session_token = %s\n' \
    "$key" "$secret" "$session_token" >"$staged" || { rm -f "$staged"; return 1; }
  mv -f "$staged" "$HOME/.aws/credentials"
}

# Background loop until the script exits: errexit is off so a failed refresh is
# retried, and sleeps run in the background so the TERM on exit ends them at once.
refresh_credentials() {
  set +e
  sleeper=
  trap '[ -z "$sleeper" ] || kill "$sleeper" 2>/dev/null; exit 0' TERM
  while :; do
    sleep 900 & sleeper=$!
    wait "$sleeper"
    sleeper=
    until write_credentials; do
      echo "::warning::could not refresh the Bedrock credentials; retrying in 60 seconds"
      sleep 60 & sleeper=$!
      wait "$sleeper"
      sleeper=
    done
  done
}

write_credentials || { echo "could not get credentials for $BEDROCK_ROLE_ARN" >&2; exit 1; }
refresh_credentials &
refresher=$!
stop_refresher() { kill "$refresher" 2>/dev/null || true; wait "$refresher" 2>/dev/null || true; trap - EXIT; }
trap stop_refresher EXIT

# Harness output reaches the live log only after the refresher stops, with commands off: text in it
# could otherwise suspend commands, and a later ::add-mask:: line would then print its value.
echo "The replay's output is printed once it ends, and kept as harness.log in the replay artifact."
rc=0
PYTHONPATH=. python3 -m torchci.greenlight_replay \
  --input "$RUNNER_TEMP/greenlight-collected/sample.csv" --presampled \
  --policy-ref "$policy_sha" \
  "${repo_args[@]}" \
  --parallelism "$GREENLIGHT_REPLAY_PARALLELISM" \
  --context-window "$GREENLIGHT_REPLAY_CONTEXT_WINDOW" \
  --output "$out/replay.csv" >"$out/harness.log" 2>&1 || rc=$?
stop_refresher
echo "$rc" >"$out/exit-code"
token=$(openssl rand -hex 16) || token=
[[ "$token" =~ ^[0-9a-f]{32}$ ]] || { echo "no stop-commands token; see harness.log in the artifact" >&2; exit "$rc"; }
echo "::stop-commands::$token"
cat "$out/harness.log"; [ -z "$(tail -c 1 "$out/harness.log")" ] || echo
echo "::$token::"
exit "$rc"
