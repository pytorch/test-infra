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
