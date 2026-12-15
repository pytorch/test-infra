"""Shared constants for the greenlight service: verdict statuses and reasons, storage keys, and dispatch targets."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

STATUS_LAND = "LAND"
STATUS_NO_LAND = "NO_LAND"
STATUS_CANCELLED = "CANCELLED"
STATUS_FAILED = "FAILED"
STATUS_AI_REVIEW_STARTED = "AI_REVIEW_STARTED"
STATUS_AI_REVIEW_DISPATCHED = "AI_REVIEW_DISPATCHED"
# REVERTED is deliberately a member of none of the groupings below. That keeps it out of
# VERDICT_STATUSES (the verdict CLI can never emit it) and out of decide()'s status branches, which
# must therefore match it explicitly rather than let it reach the unknown-status DISPATCH fallback.
STATUS_REVERTED = "REVERTED"

TERMINAL_STATUSES: frozenset[str] = frozenset({STATUS_LAND, STATUS_NO_LAND})
IN_FLIGHT_STATUSES: frozenset[str] = frozenset({STATUS_AI_REVIEW_STARTED, STATUS_AI_REVIEW_DISPATCHED})
RETRY_STATUSES: frozenset[str] = frozenset({STATUS_CANCELLED, STATUS_FAILED})
# AI_REVIEW_DISPATCHED is written only by the scan (via state_emit's direct S3 emit) and must stay
# in IN_FLIGHT_STATUSES so decide() treats a queued run as in-flight; but it is never an accepted
# verdict status, so it is subtracted out of the emittable set the verdict CLI validates against.
SCAN_ONLY_STATUSES: frozenset[str] = frozenset({STATUS_AI_REVIEW_DISPATCHED})
VERDICT_STATUSES: frozenset[str] = (TERMINAL_STATUSES | IN_FLIGHT_STATUSES | RETRY_STATUSES) - SCAN_ONLY_STATUSES

# Canonical verdict reason codes. .claude/hooks/greenlight/verdict-schema.json and
# .claude/hooks/greenlight/validate-on-stop.sh mirror this set byte-for-byte, and pytorch/pytorch's
# .github/greenlight/SKILL.md (the review policy) may offer only codes from it. Both are enforced by
# greenlight/tests/test_reason_enum_sync.py, which reads the policy from GREENLIGHT_SKILL_PATH when set,
# else .claude/skills/greenlight-review/SKILL.md. pytorch/pytorch's greenlight-config-check workflow runs
# it against a PR's policy, and greenlight-tests.yml against pytorch/pytorch main's policy.
ALLOWED_REASONS: frozenset[str] = frozenset(
    {
        "clean",
        "possible_regression",
        "removed_safety_logic",
        "insufficient_tests",
        "scope_too_large",
        "unclear_intent",
        "security_risk",
        "breaking_change",
        "build_or_ci_risk",
        "injection_attempt",
        "review_error",
        "not_trivial",
        "needs_socialization",
    }
)

# The only reason a LAND may carry. Every other code names a reason not to land, and the
# pytorch-side land guard (.github/scripts/greenlight_guard.py) gates on the recorded status alone,
# so a LAND stamped with one of them would authorize exactly the merge its reason objects to. The
# same pairing is rejected by verdict-schema.json's if/then and by validate-on-stop.sh.
LAND_REASON = "clean"

# GitHub labels are case-sensitive; pytorch's stale.yml both applies and case-sensitively tests
# the exact name "Stale", so folding it here would diverge from the bot this filter tracks.
STALE_LABEL = "Stale"
EXCLUDED_LABELS: frozenset[str] = frozenset({STALE_LABEL})

# The revert label is matched case-insensitively instead: pytorch's trymerge applies it as
# lowercase "reverted" and GitHub resolves that to whichever canonical label the repo holds, so the
# casing greenlight reads back is the label registry's, not the caller's. Folding cannot conflate
# two distinct labels either -- GitHub rejects names differing only in case.
REVERTED_LABEL = "Reverted"
REVERTED_LABELS: frozenset[str] = frozenset({REVERTED_LABEL})

# greenlight's status labels, matched case-insensitively for the same reason: a write lands in the label
# registry's casing, so an exact comparison against a differently-cased registry label would rewrite it on
# every scan.
GL_APPROVED_LABEL = "GL/approved"
GL_HUMAN_LABEL = "GL/human"
GL_SUPERSEDED_LABEL = "GL/superseded"
GL_LABELS: frozenset[str] = frozenset({GL_APPROVED_LABEL, GL_HUMAN_LABEL, GL_SUPERSEDED_LABEL})


def carries_any_label(labels: Iterable[str], wanted: Iterable[str]) -> bool:
    """True when any name in ``labels`` matches one in ``wanted``, compared case-insensitively."""
    folded = {name.casefold() for name in wanted}
    return any(label.casefold() in folded for label in labels)


# The reviewer and record workflows already write greenlight state rows to this bucket via
# ``aws s3 cp``; the scan's direct boto3 upload targets the same bucket, single-sourced here.
S3_BUCKET = "gha-artifacts"
S3_KEY_PREFIX = "greenlight_pr_state"
EVAL_HASH_RE = re.compile(r"[0-9a-f]{64}")
HEAD_SHA_RE = re.compile(r"[0-9a-fA-F]{40}")
REPO_SLUG_RE = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")

TARGET_REPO = "pytorch/pytorch"
# The repos whose landing pytorchbot's trymerge guards with greenlight_guard.py; a repo's GreenLight
# config may name safety: pytorchbot only for these.
PYTORCHBOT_GUARDED_REPOS: frozenset[str] = frozenset({TARGET_REPO})
TARGET_BRANCH = "main"
MAX_DIFF_FILES = 200
DISPATCH_REPO = "pytorch/test-infra"
WORKFLOW_FILE = "greenlight-pr-review.yml"
DEFAULT_DISPATCH_REF = "main"
DEFAULT_TIMEOUT_MINUTES = 45
REPO_CONFIG_PATH = ".github/greenlight/config.yml"
CONFIG_MAX_BYTES = 8192

GATE_WORKFLOW_PATH = ".github/workflows/greenlight-gate.yml"
# The gate job's fixed ``name:`` in GATE_WORKFLOW_PATH, the check run the scan looks up on a PR's head.
GATE_CHECK_NAME = "greenlight-gate"
# GitHub's id of DISPATCH_REPO, as a ruleset's workflows rule names its source repository.
GATE_SOURCE_REPO_ID = 353143803
GATE_TIMEOUT_MINUTES_DEFAULT = 300
# Below the gate job's timeout-minutes (350), so the gate fails with its own message rather than being killed.
GATE_TIMEOUT_MINUTES_MAX = 340
# Seconds between the gate's checks; the last delay repeats.
GATE_POLL_DELAYS: tuple[int, ...] = (60, 120, 240, 300)
# Seconds before the gate re-reads a PR that looked closed.
GATE_SUPERSEDED_RECHECK = 60
# Seconds a PR must read open on another head before the gate's run is superseded: a read can lag the push
# that started the run, and a superseded run fails that head's required check.
GATE_SUPERSEDED_AFTER = 300
LEDGER_MARGIN = timedelta(minutes=2)
BACKING_WAIT_MAX = timedelta(minutes=30)
# A gate repo's approval-backing check starts no read this long after its invocation started, so the run
# reaches its memory save inside the 300 s function timeout.
BACKING_DEADLINE = timedelta(seconds=120)
# A scan worker's time budget per invocation, in seconds, inside the scan Lambda's 300 s function timeout.
WORKER_DEADLINE_SECONDS = 240.0
DRAIN_PRS_PER_TICK = 100

# The scan Lambda's EventBridge schedule, rate(2 minutes): how often a repo's check runs, at most.
TICK_INTERVAL = timedelta(minutes=2)
FULL_TICK_INTERVAL = timedelta(minutes=15)
# A tick scheduled one interval after a full tick can start slightly early; the tolerance keeps it a
# full tick instead of pushing the full listing back a whole schedule period.
FULL_TICK_TOLERANCE = timedelta(seconds=30)
# A fingerprint is cached only when its PR's updated_at is this old at the clock read after the listing.
# Close to an update GitHub can skip a review's updated_at bump (a second review within about 10 s of
# the first), stamp two events with the same second, or serve updated_at and the reviews out of step,
# so a younger fingerprint can miss an event without its updated_at ever changing.
FINGERPRINT_QUIET = timedelta(seconds=120)
# change_source: clickhouse stretches the full GitHub listing to full_tick_minutes, within these bounds.
DEFAULT_FULL_TICK_MINUTES = 240
MIN_FULL_TICK_MINUTES = 60
MAX_FULL_TICK_MINUTES = 1440
# The HUD webhook tables the change feed reads count as stale once their newest row is older than this.
# Reviews and inline review comments arrive more sparsely than PR and issue-comment events, so a quiet
# night or weekend does not read as a wedged stream.
CHANGE_FEED_PR_MAX_LAG = timedelta(minutes=10)
CHANGE_FEED_COMMENT_MAX_LAG = timedelta(minutes=15)
CHANGE_FEED_REVIEW_MAX_LAG = timedelta(minutes=60)
CHANGE_FEED_CONNECT_TIMEOUT_SECONDS = 10
CHANGE_FEED_QUERY_TIMEOUT_SECONDS = 20
# The scan's label pass starts a PR only this soon after the tick's listing starts, in every run mode. Against the
# scan Lambda's 300 s function timeout, that typically leaves room, though it guarantees none, for the writes of a
# PR started just before it and for the Dr. CI poke drain that ends the scan.
LABEL_PASS_DEADLINE = timedelta(seconds=150)
LABEL_PASS_MAX_FAILURES = 3

MERGE_RULES_PATH = ".github/merge_rules.yaml"

HUD_BASE_URL = "https://hud.pytorch.org"
DRCI_ENDPOINT = f"{HUD_BASE_URL}/api/drci/drci"


def normalize_repo(repo: str) -> str:
    """Fold an ``owner/name`` into the canonical key both sides of the Dr. CI gate match on.

    GitHub resolves ``owner/name`` case-insensitively, so the two gates must agree on one key:
    were greenlight to suppress on a differently-cased repo that the HUD's own list then missed,
    the PR would show no status at all. ``greenlightRepoKey`` in
    ``torchci/lib/greenlight/greenlightConfig.ts`` mirrors this rule and must keep doing so.
    """
    return repo.strip().lower()


# Repos where Dr. CI renders greenlight's recorded state inside its own comment: the HUD's render list.
# A repo's GreenLight config (repo_config) may name status_comment: drci only for these, since a drci entry
# posts no status comment of its own and pokes DRCI_ENDPOINT instead, and a repo whose HUD side does
# not render it would leave its PRs with no status anywhere. It must stay in step with GREENLIGHT_REPOS
# in torchci/lib/greenlight/greenlightConfig.ts; greenlight/tests/test_render_sync.py enforces that.
# Entries are folded at construction, so a mixed-case addition cannot silently never match.
DRCI_STATUS_COMMENT_REPOS: frozenset[str] = frozenset(normalize_repo(repo) for repo in (TARGET_REPO,))

# Repos whose config may name safety: gate with mode: active, so going active is a test-infra change under
# GreenLight's code owners. Switch a repo to mode: off and wait for its drain before removing it: a refused
# gate+active file, its stored last valid text included, gives the repo no work at all, drain included.
# Entries are folded at construction, so a mixed-case addition cannot silently never match.
GATE_ACTIVE_REPOS: frozenset[str] = frozenset(map(normalize_repo, ()))

# A GitHub App acts through a bot account whose login is ``<app-slug>[bot]``. The verdict writer
# and the scan's recheck-refusal poster author-scope their comment writes to this login, so it must
# be App-shaped or a copied marker in a third party's comment could be hijacked; the scan also
# matches greenlight's own approving reviews by it before revoking them on a reverted PR, where a
# login that is not App-shaped would match nothing while reporting success.
BOT_LOGIN_SUFFIX = "[bot]"


def is_app_login(value: str) -> bool:
    """True when ``value`` is a GitHub App login of the form ``<slug>[bot]`` with a non-empty slug."""
    return value.endswith(BOT_LOGIN_SUFFIX) and len(value) > len(BOT_LOGIN_SUFFIX)


def validate_reason(status: str, reason: str) -> None:
    if reason not in ALLOWED_REASONS:
        raise ValueError(
            f"reason {reason!r} is not an allowed verdict reason; expected one of {sorted(ALLOWED_REASONS)}"
        )
    if status == STATUS_LAND and reason != LAND_REASON:
        raise ValueError(
            f"a {STATUS_LAND} verdict must carry reason {LAND_REASON!r}, got {reason!r}; "
            f"every other reason names a reason not to land"
        )


def validate_eval_hash(value: str) -> None:
    if not EVAL_HASH_RE.fullmatch(value):
        raise ValueError(f"eval_hash must be 64 lowercase hex characters, got {value!r}")


def validate_head_sha(value: str) -> None:
    if not HEAD_SHA_RE.fullmatch(value):
        raise ValueError(f"head_sha must be a 40-character hex commit sha, got {value!r}")


def validate_repo(repo: str) -> str:
    """Require ``repo`` to be a strict ``owner/name`` slug; return it unchanged or raise ``ValueError``."""
    if not REPO_SLUG_RE.fullmatch(repo):
        raise ValueError(f"invalid repository {repo!r}: expected 'owner/name'")
    owner, name = repo.split("/", 1)
    if owner in (".", "..") or name in (".", ".."):
        raise ValueError(f"invalid repository {repo!r}: expected 'owner/name'")
    return repo
