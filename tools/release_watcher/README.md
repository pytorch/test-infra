# Release watcher

Watches the active PyTorch releases on the [Release Portal](https://hud.pytorch.org/release)
from a machine that stays up, and posts to Slack (or wherever `NOTIFY_CMD` sends it):

- **Alarms**, checked on every run (hourly by default): a step that became blocking or
  overdue. Each alarm is posted once, with a diagnosis by `claude -p` using the
  `release-watcher` agent of this repo; an alarm that clears and comes back is posted again.
- **A daily digest**, after the portal's daily refresh: for each active release, the steps
  of its current phase that can be done now (not done, and every step they depend on is
  done), and any blocking or overdue step of the other phases.

The portal shows what the collectors of GitHub Analytics Daily wrote at about 14:00 UTC.
Before the digest, `live.py` runs the same collectors locally without writing to
ClickHouse, so the digest uses their current results and marks the steps whose state
changed since the portal's refresh.

## Files

| File | What it does |
| --- | --- |
| `run.sh` | One cycle: the digest when due, then the alarms. `run.sh digest` posts the digest now. |
| `loop.sh` | Runs `run.sh` every `RELWATCH_INTERVAL` seconds. |
| `check.py` | Prints the alarms that are new since the last run (state in `state.json`). |
| `digest.py` | Prints the daily digest. |
| `live.py` | Runs the collectors in `tools/analytics` locally and writes `live.json`. |
| `gh_context.sh` | The failed runs and jobs of the newest nightly, given to the diagnosis. |

State, logs and the blobless pytorch clone that `github_analyze.py` needs are kept in
`$RELWATCH_HOME` (default `~/.release-watcher`).

## Setup

Needs `python3`, `gh`, `jq`, `uv` (for the collectors) and, for diagnoses, `claude`.

```bash
mkdir -p ~/.release-watcher
cp tools/release_watcher/config.env.example ~/.release-watcher/config.env
$EDITOR ~/.release-watcher/config.env   # GITHUB_TOKEN and NOTIFY_CMD
tools/release_watcher/run.sh digest      # try it
screen -dmS release-watcher tools/release_watcher/loop.sh   # or tmux, or a @reboot cron entry
```

`run.sh` writes to `$RELWATCH_HOME/watcher.log` and the time of the last good run to
`$RELWATCH_HOME/heartbeat`. Delete `state.json` to have the current alarms posted again,
and `digest_last` to have the digest posted again today.
