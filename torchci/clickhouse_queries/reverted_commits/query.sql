-- This query is used by fetchHud to find which of the given commits were later reverted on the
-- default branch, so that force merges that ended in a revert can be highlighted on HUD.
--
-- A revert is matched by the "This reverts commit <sha>" line that git writes into the revert
-- commit's message. Every commit of a push is checked, not just the head commit, because a
-- revert can land as a non-final commit of a multi-commit push.
SELECT DISTINCT
    extract(tupleElement(c, 2), 'This reverts commit ([0-9a-f]{40})') AS reverted_sha,
    tupleElement(c, 1) AS revert_sha
FROM (
    SELECT arrayJoin(arrayZip(commits.id, commits.message)) AS c
    FROM default.push
    PREWHERE push.ref IN ('refs/heads/main', 'refs/heads/master')
    WHERE
        push.repository.full_name = {repo: String}
        -- A revert can only land after the commit it reverts, so the caller passes the time of
        -- the oldest commit in shas as the lower bound.
        AND tupleElement(head_commit, 'timestamp') >= {startTime: DateTime64(3)}
)
WHERE
    (tupleElement(c, 2) LIKE 'Revert %' OR tupleElement(c, 2) LIKE 'Back out%')
    AND reverted_sha IN {shas: Array(String)}
