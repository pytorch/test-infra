import logging
from datetime import timedelta

import pytest

from greenlight import constants, drci_poke, verdict_labels


def test_status_string_values():
    assert constants.STATUS_LAND == "LAND"
    assert constants.STATUS_NO_LAND == "NO_LAND"
    assert constants.STATUS_CANCELLED == "CANCELLED"
    assert constants.STATUS_FAILED == "FAILED"
    assert constants.STATUS_AI_REVIEW_STARTED == "AI_REVIEW_STARTED"
    assert constants.STATUS_AI_REVIEW_DISPATCHED == "AI_REVIEW_DISPATCHED"


def test_verdict_statuses_excludes_scan_only_dispatched():
    # VERDICT_STATUSES is the emittable set the verdict CLI validates against; the scan-only
    # AI_REVIEW_DISPATCHED must not appear here (it would post a misleading "did not complete").
    assert sorted(constants.VERDICT_STATUSES) == [
        "AI_REVIEW_STARTED",
        "CANCELLED",
        "FAILED",
        "LAND",
        "NO_LAND",
    ]
    assert constants.STATUS_AI_REVIEW_DISPATCHED not in constants.VERDICT_STATUSES


def test_scan_only_statuses_is_dispatched_and_stays_in_flight_for_decide():
    assert sorted(constants.SCAN_ONLY_STATUSES) == ["AI_REVIEW_DISPATCHED"]
    # decide() must still treat a queued dispatch as in-flight, so it stays in IN_FLIGHT_STATUSES.
    assert constants.SCAN_ONLY_STATUSES <= constants.IN_FLIGHT_STATUSES
    assert constants.STATUS_AI_REVIEW_DISPATCHED in constants.IN_FLIGHT_STATUSES


def test_scanner_groupings_membership():
    assert sorted(constants.TERMINAL_STATUSES) == ["LAND", "NO_LAND"]
    assert sorted(constants.IN_FLIGHT_STATUSES) == ["AI_REVIEW_DISPATCHED", "AI_REVIEW_STARTED"]
    assert sorted(constants.RETRY_STATUSES) == ["CANCELLED", "FAILED"]


def test_scanner_groupings_partition_verdict_statuses():
    # The three decide() groupings are pairwise disjoint; minus the scan-only status they are
    # exactly the emittable verdict statuses.
    union = constants.TERMINAL_STATUSES | constants.IN_FLIGHT_STATUSES | constants.RETRY_STATUSES
    total = len(constants.TERMINAL_STATUSES) + len(constants.IN_FLIGHT_STATUSES) + len(constants.RETRY_STATUSES)
    assert total == len(union)
    assert union - constants.SCAN_ONLY_STATUSES == constants.VERDICT_STATUSES


def test_a_full_tick_is_due_fifteen_minutes_on_less_thirty_seconds_of_tolerance():
    assert timedelta(minutes=15) == constants.FULL_TICK_INTERVAL
    assert timedelta(seconds=30) == constants.FULL_TICK_TOLERANCE


def test_a_fingerprint_is_cached_only_two_minutes_after_its_prs_last_update():
    assert timedelta(minutes=2) == constants.FINGERPRINT_QUIET


def test_gl_approved_label_value():
    assert constants.GL_APPROVED_LABEL == "GL/approved"


def test_gl_human_label_value():
    assert constants.GL_HUMAN_LABEL == "GL/human"


def test_gl_superseded_label_value():
    assert constants.GL_SUPERSEDED_LABEL == "GL/superseded"


def test_gl_labels_are_exactly_the_three_status_labels():
    assert sorted(constants.GL_LABELS) == ["GL/approved", "GL/human", "GL/superseded"]


def test_verdict_labels_cover_exactly_the_terminal_statuses():
    assert set(verdict_labels._VERDICT_LABELS) == constants.TERMINAL_STATUSES


def test_label_pass_deadline_value():
    assert timedelta(seconds=150) == constants.LABEL_PASS_DEADLINE


def test_label_pass_max_failures_value():
    assert constants.LABEL_PASS_MAX_FAILURES == 3


def test_s3_key_prefix_value():
    assert constants.S3_KEY_PREFIX == "greenlight_pr_state"


def test_s3_bucket_value():
    assert constants.S3_BUCKET == "gha-artifacts"


def test_eval_hash_re_matches_64_lowercase_hex():
    assert constants.EVAL_HASH_RE.fullmatch("0123456789abcdef" * 4)


@pytest.mark.parametrize("bad", ["", "abc", "A" * 64, "g" * 64, "a" * 63, "a" * 65])
def test_eval_hash_re_rejects_non_hash(bad):
    assert constants.EVAL_HASH_RE.fullmatch(bad) is None


def test_head_sha_re_matches_40_hex_either_case():
    assert constants.HEAD_SHA_RE.fullmatch("aB" * 20)


@pytest.mark.parametrize("bad", ["", "abc", "g" * 40, "a" * 39, "a" * 41])
def test_head_sha_re_rejects_non_sha(bad):
    assert constants.HEAD_SHA_RE.fullmatch(bad) is None


def test_validate_eval_hash_accepts_64_lowercase_hex():
    constants.validate_eval_hash("0123456789abcdef" * 4)


@pytest.mark.parametrize("bad", ["", "abc", "A" * 64, "g" * 64, "a" * 63, "a" * 65])
def test_validate_eval_hash_rejects(bad):
    with pytest.raises(ValueError, match="eval_hash must be 64 lowercase hex characters"):
        constants.validate_eval_hash(bad)


def test_validate_eval_hash_message_includes_value_repr():
    with pytest.raises(ValueError, match=r"got 'nope'"):
        constants.validate_eval_hash("nope")


def test_validate_head_sha_accepts_40_hex_either_case():
    constants.validate_head_sha("aB" * 20)


@pytest.mark.parametrize("bad", ["", "abc", "g" * 40, "a" * 39, "a" * 41, "refs/heads/main"])
def test_validate_head_sha_rejects(bad):
    with pytest.raises(ValueError, match="head_sha must be a 40-character hex commit sha"):
        constants.validate_head_sha(bad)


def test_validate_head_sha_message_includes_value_repr():
    with pytest.raises(ValueError, match=r"got 'nope'"):
        constants.validate_head_sha("nope")


def test_dispatch_constants_values():
    assert constants.DISPATCH_REPO == "pytorch/test-infra"
    assert constants.WORKFLOW_FILE == "greenlight-pr-review.yml"
    assert constants.DEFAULT_DISPATCH_REF == "main"
    assert constants.DEFAULT_TIMEOUT_MINUTES == 45


def test_merge_rules_constants_values():
    assert constants.TARGET_REPO == "pytorch/pytorch"
    assert constants.MERGE_RULES_PATH == ".github/merge_rules.yaml"


def test_max_diff_files_value():
    # GitHub's file listing stops at 3000 entries; a cap at or above that would take a truncated listing as complete.
    assert constants.MAX_DIFF_FILES == 200


def test_target_branch_value():
    # A PR must be based on this branch unless it is a ghstack PR or in a GitHub-native stack whose trunk is
    # this branch, as trymerge requires.
    assert constants.TARGET_BRANCH == "main"


def test_drci_endpoint_value():
    assert constants.DRCI_ENDPOINT == "https://hud.pytorch.org/api/drci/drci"


def test_drci_status_comment_repos_is_only_target_repo():
    # Only pytorch/pytorch delegates its status comment today; every other repo keeps the
    # greenlight-authored comment, so widening this set changes behaviour for real repos.
    assert sorted(constants.DRCI_STATUS_COMMENT_REPOS) == ["pytorch/pytorch"]
    assert constants.TARGET_REPO in constants.DRCI_STATUS_COMMENT_REPOS


def test_drci_status_comment_repos_entries_are_normalized():
    # Lookup folds case, so an entry that is not already folded could never match. This pins
    # the fold to set construction rather than to whoever happens to add the next repo.
    for repo in constants.DRCI_STATUS_COMMENT_REPOS:
        assert repo == constants.normalize_repo(repo)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("pytorch/pytorch", "pytorch/pytorch"),
        ("PyTorch/PyTorch", "pytorch/pytorch"),
        ("  PYTORCH/PyTorch  ", "pytorch/pytorch"),
        ("\tPytorch/Vision\n", "pytorch/vision"),
    ],
)
def test_normalize_repo_folds_case_and_surrounding_space(raw, expected):
    # greenlightRepoKey in torchci/lib/greenlight/greenlightConfig.ts mirrors this exactly;
    # the two gates disagreeing on the key leaves a PR with no status on either surface.
    assert constants.normalize_repo(raw) == expected


def test_normalize_repo_does_not_repair_whitespace_around_the_separator():
    # The whole key is folded, not its halves, so interior space survives and the gate fails
    # closed. Pinned on both sides: repairing it here alone would suppress greenlight's comment
    # on a key the HUD's own gate still misses.
    assert constants.normalize_repo("  pytorch  /  pytorch  ") == "pytorch  /  pytorch"
    assert constants.normalize_repo("  pytorch  /  pytorch  ") not in constants.DRCI_STATUS_COMMENT_REPOS


@pytest.mark.parametrize("repo", ["pytorch/pytorch", "PyTorch/PyTorch", "  pytorch/pytorch  "])
def test_drci_status_comment_repos_match_the_target_repo_in_any_case(repo):
    assert constants.normalize_repo(repo) in constants.DRCI_STATUS_COMMENT_REPOS


@pytest.mark.parametrize("repo", ["pytorch/vision", "pytorch/test-infra", "", "pytorch", "pytorch/pytorch-fork"])
def test_drci_status_comment_repos_exclude_other_repos(repo):
    assert constants.normalize_repo(repo) not in constants.DRCI_STATUS_COMMENT_REPOS


def test_pytorchbot_guarded_repos_is_only_the_target_repo():
    assert frozenset({constants.TARGET_REPO}) == constants.PYTORCHBOT_GUARDED_REPOS


@pytest.mark.parametrize(
    "repo",
    ["pytorch/pytorch", "meta-pytorch/torchcodec", "org_1/repo.name-2", "A.B/c_d-e"],
)
def test_validate_repo_accepts_owner_name_slugs(repo):
    assert constants.validate_repo(repo) == repo


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "pytorch",
        "/pytorch",
        "pytorch/",
        "pytorch/a/b",
        "../etc",
        "pytorch/..",
        "./pytorch",
        "pytorch/.",
        "../..",
        "pytorch/a?b=1",
        "pytorch/a#frag",
        " pytorch/pytorch",
        "pytorch/pytorch ",
        "pytorch/pytorch\n",
        "pytorch/a b",
    ],
)
def test_validate_repo_rejects_malformed_or_traversal_slugs(bad):
    with pytest.raises(ValueError, match="invalid repository"):
        constants.validate_repo(bad)


@pytest.mark.parametrize("bad", ["../etc", "pytorch/..", "./pytorch", "pytorch/a/b", "pytorch/a?x=1", "pytorch/a#b"])
def test_drci_poke_rejects_bad_repo_slugs_without_requesting(bad, make_config, caplog):
    def _boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("should not be called")

    with caplog.at_level(logging.ERROR, logger="greenlight"):
        drci_poke.poke(bad, 1, make_config(drci_token="k", drci_poke_delay_seconds=0.0), sleep=_boom, post=_boom)  # type: ignore[arg-type]

    assert any("is not in owner/name form" in record.getMessage() for record in caplog.records)


def test_the_scan_budgets_floors_and_caps():
    assert timedelta(minutes=2) == constants.TICK_INTERVAL
    assert timedelta(seconds=240) == constants.WORKER_DEADLINE
    assert timedelta(seconds=330) == constants.LEASE_DURATION
    assert constants.STALE_RUN_TICKS == 3
    assert constants.OTHER_REPO_REQUEST_BUDGET == 400
    assert constants.QUOTA_FLOOR_OTHERS == 3000
    assert constants.QUOTA_FLOOR_PRIMARY == 1000
    assert constants.QUOTA_REFRESH_REQUESTS == 25
    assert constants.OTHERS_DISPATCH_POOL == 10
    assert constants.OTHER_REPO_MAX_DISPATCHES == 5
    assert timedelta(seconds=600) == constants.CONFIG_ABSENT_TTL
    assert constants.MEMORY_MAX_BYTES == 300 * 1024
    assert timedelta(minutes=15) == constants.RATE_LIMIT_LATCH_MAX
    assert timedelta(seconds=60) == constants.RATE_LIMIT_DEFAULT_WAIT
    assert timedelta(seconds=45) == constants.FANOUT_BUDGET


def test_a_run_ends_inside_the_function_timeout_and_its_lease_outlives_it():
    function_timeout = timedelta(seconds=300)
    assert constants.WORKER_DEADLINE < function_timeout < constants.LEASE_DURATION
    assert constants.FANOUT_BUDGET < constants.WORKER_DEADLINE
    assert constants.QUOTA_FLOOR_PRIMARY < constants.QUOTA_FLOOR_OTHERS
    assert constants.OTHER_REPO_MAX_DISPATCHES <= constants.OTHERS_DISPATCH_POOL
