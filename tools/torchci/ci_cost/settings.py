"""Every constant the CLI uses, in one place. The ones the cost page also
uses say where (torchci/lib/...); change both together."""

from pathlib import Path


REPO = "pytorch/pytorch"

# Each owner's frozen baselines and the growth allowed over them. The CLI
# writes it (config.py renders it).
REPO_ROOT = Path(__file__).resolve().parents[3]
OWNER_GROWTH = REPO_ROOT / "ci_cost" / "owner-growth.json"
OWNER_GROWTH_VERSION = 1
# Runner label -> capacity bucket. The CLI writes it (buckets.py renders it);
# the cost page imports it (capacity.ts).
RUNNER_LABEL_BUCKETS = REPO_ROOT / "ci_cost" / "runner-label-buckets.json"

# test_cost's two splits of a job's runner time among its test files. The
# file keeps both; its alerts.attribution is the one alerts compare, and the
# one the CLI ranks owners by and shows.
ATTRIBUTIONS = {
    "occupancy": "occupancy_runner_milliseconds",
    "test_ratio": "test_ratio_runner_milliseconds",
}
# The Growth tab's attribution when its URL names none (growthUrl.ts
# DEFAULT_GROWTH_ATTRIBUTION): links name another one.
GROWTH_TAB_ATTRIBUTION = "test_ratio"
# Capacity buckets (capacity.ts CAPACITY_BUCKETS).
BUCKETS = ("elastic_cpu", "elastic_gpu", "fixed")
ELASTIC = ("elastic_cpu", "elastic_gpu")
# test_cost.trigger values; baselines count push:main.
TRIGGERS = ("push:main", "pull_request", "ciflow", "other")
MAIN = "push:main"

# The growth allowed over the baseline in whole percent: the page's default
# and most (growth.ts DEFAULT_GROWTH_PCT, MAX_GROWTH_PCT). A new owner gets
# the default for elastic CPU and GPU, and none (not alerted) for fixed.
DEFAULT_GROWTH_PCT = 25
MAX_GROWTH_PCT = 300
NEW_OWNER_GROWTH = {
    "elastic_cpu": DEFAULT_GROWTH_PCT,
    "elastic_gpu": DEFAULT_GROWTH_PCT,
    "fixed": None,
}
# propose --min-hours: elastic CPU + GPU h/commit an owner needs, over the
# window or the last RECENT_DAYS whole days (growth.ts DEFAULT_GROWTH_WINDOW).
MIN_HOURS = 0.5
RECENT_DAYS = 5
# A day is whole (no longer filling) once its latest computation started at
# least this long after the day began (query.ts FILLING_HOURS).
FILLING_HOURS = 27

# The Growth tab, for links (pages/tests/[organization]/[repo]/cost/growth).
HUD_GROWTH_URL = "https://hud.pytorch.org/tests/pytorch/pytorch/cost/growth"

# The growth alerts (alerts commands): one Grafana rule per alerted owner, all
# in one group, each reading the latest sync of ALERT_DATABASE.cost_config at
# every evaluation (rules.py). Settings, not flags: the rule SQL, title,
# labels and receiver are hashed into each rule's state, so changing one of
# them resets every rule. Moving to ci is a reviewed PR.
ALERT_DATABASE = "fortesting"
# GRAFANA_URL overrides it; GRAFANA_TOKEN is a service account token, needed
# by the alerts commands only.
GRAFANA_URL = "https://pytorchci.grafana.net"
GRAFANA_TIMEOUT_S = 30
# The ClickHouse data source the rules query.
ALERT_DATASOURCE_UID = "ceczcsck1b20wb"
ALERT_FOLDER_UID = "ftpx6r"
ALERT_GROUP = "growth"
# How often the group evaluates (alerts apply --interval overrides it, for
# drills): the data is daily.
ALERT_INTERVAL = "6h"
# Rule UIDs: the prefix and a slug of the owner's name, 40 characters at most.
ALERT_UID_PREFIX = "growth-"
# The only receiver and labels (besides owner) a rule may have, checked before
# and after every write: canary only for now. Routing to alerting-infra needs
# its group-aware Issue handling first (owner-grouped notifications; the
# Lambda reads alerts[0]).
ALERT_RECEIVER = "growth-canary-george"
ALERT_LABELS = {"family": "ci-growth", "type": "test"}
ALERT_REPEAT_INTERVAL = "24h"
# The least rise over the baseline that opens, in h/commit (growth.ts
# OPEN_FLOORS; change both together).
ALERT_FLOORS = {"elastic_cpu": 0.5, "elastic_gpu": 0.25}
# Rules return no rows (the alerts keep their state) when ci.test_cost's last
# whole day is older than this many days.
ALERT_MAX_LAG_DAYS = 3
# Rules alerts apply deletes without --allow-delete.
ALERT_MAX_DELETES = 1
