-- This query is used by fetchHud to get the force merge status of the pull requests so that
-- they can be highlighted on HUD. Specifically, force merges with failures are highlighted
-- with a darker shade of orange while regular force merges due to impatience are marked with
-- yellow. The logic needs to be in sync with weekly_force_merge_stats query.
WITH all_merges AS (
  SELECT
    skip_mandatory_checks,
    LENGTH(failed_checks) AS failed_checks_count,
    LENGTH(ignore_current_checks) AS ignored_checks_count,
    LENGTH(pending_checks) AS pending_checks_count,
    LENGTH(flaky_checks) + LENGTH(broken_trunk_checks) AS flaky_or_broken_trunk_checks_count,
    ignore_current,
    is_failed,
    pr_num,
    merge_commit_sha
  FROM
    merges
  WHERE
    owner = {owner: String}
    AND project = {project: String}
    AND merge_commit_sha IN {shas: Array(String)}
),
-- A legit force merge needs to satisfy one of the two conditions below:
-- 1. skip_mandatory_checks is true (-f) and failed_checks_count > 0 (with failures) or pending_checks_count > 0 (impatience).
--    Under this condition, if a force merge (-f) is done when there is no failure and all jobs have finished, it's arguably
--    just a regular merge in disguise.
-- 2. ignore_current is true (-i) and is_failed is false (indicating a successful merge) and ignored_checks_count > 0 (has failures).
--    As -i still waits for all remaining jobs to finish, this shouldn't be counted toward force merge due to impatience.
--
-- If none applies, the merge should be counted as a regular merge regardless of the use of -f or -i. We could track that
-- (regular merges masquerading as force merges) to understand how devs use (or abuse) these flags, but that's arguably a
-- different case altogether.
force_merges_with_failed_checks AS (
  SELECT
    IF(
      (
        skip_mandatory_checks = true
        AND (
          failed_checks_count > 0
          OR pending_checks_count > 0
        )
      )
      OR (
        ignore_current = true
        AND is_failed = false
        AND ignored_checks_count > 0 -- if no checks were ignored, it's not a force merge
        ),
      1,
      0
    ) AS force_merge,
    skip_mandatory_checks,
    failed_checks_count,
    flaky_or_broken_trunk_checks_count,
    ignored_checks_count,
    pr_num,
    merge_commit_sha,
  FROM
    all_merges
)
SELECT
  pr_num,
  merge_commit_sha,
  force_merge,
  IF(
    (
      force_merge = 1
      AND (
        failed_checks_count > 0
        OR ignored_checks_count > 0
      )
    ),
    1,
    0
  ) AS force_merge_with_failures,
  -- A force merge (-f) where every failure was marked as flaky or broken trunk, but there were
  -- more than 10 of them. The merge bot ignores such failures only up to that number
  -- (IGNORABLE_FAILED_CHECKS_THESHOLD in trymerge.py of pytorch/pytorch). Above it, it puts all
  -- of them into failed_checks and refuses a regular merge. This captures CI outages. It is a
  -- subset of force_merge_with_failures.
  IF(
    (
      force_merge = 1
      AND skip_mandatory_checks = true
      AND flaky_or_broken_trunk_checks_count > 10
      -- failed_checks has nothing but the flaky and broken trunk failures
      AND failed_checks_count = flaky_or_broken_trunk_checks_count
    ),
    1,
    0
  ) AS force_merge_ci_outage
FROM
  force_merges_with_failed_checks
WHERE
  force_merge = 1
