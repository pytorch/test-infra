-- This query is used by fetchHud to find which of the given commits were later reverted on the
-- default branch, so that force merges that ended in a revert can be highlighted on HUD.
--
-- A revert is matched by the "This reverts commit <sha>" line that git writes into the revert
-- commit's message. Every commit of a push is checked, not just the head commit, because a
-- revert can land as a non-final commit of a multi-commit push.
--
-- A revert with `-c ghfirst` is an internal-first rollback, not a CI verdict, so it is left out,
-- as in ai_suppression_merges. The revert message does not name the classification, so it is
-- read from the revert command, which the message links to as a comment on the reverted PR.
-- A revert without such a comment, or without a classification, is kept.
SELECT DISTINCT
    r.reverted_sha AS reverted_sha,
    r.revert_sha AS revert_sha
FROM (
    SELECT
        extract(tupleElement(c, 2), 'This reverts commit ([0-9a-f]{40})') AS reverted_sha,
        tupleElement(c, 1) AS revert_sha,
        toInt64OrZero(
            extract(tupleElement(c, 2), '#issuecomment-(\\d+)\\)\\)')
        ) AS trigger_comment_id
    FROM (
        SELECT arrayJoin(arrayZip(commits.id, commits.message)) AS c
        FROM default.push
        PREWHERE push.ref IN ('refs/heads/main', 'refs/heads/master')
        WHERE
            push.repository.full_name = {repo: String}
            -- A revert can only land after the commit it reverts, so the caller passes the time
            -- of the oldest commit in shas as the lower bound.
            AND tupleElement(head_commit, 'timestamp') >= {startTime: DateTime64(3)}
    )
    WHERE
        (tupleElement(c, 2) LIKE 'Revert %' OR tupleElement(c, 2) LIKE 'Back out%')
        AND reverted_sha IN {shas: Array(String)}
) AS r
LEFT JOIN (
    -- The classification of every revert command on the PRs of the given commits. The caller
    -- passes the issue URLs of those PRs, so this does not have to read the push table again.
    -- The -m message is removed first, because it can contain a "-c ..." of its own.
    SELECT
        id AS comment_id,
        extract(
            replaceRegexpOne(
                argMax(body, updated_at),
                '(?s)(?:-m|--message)[\\s =]+(?:"(?:[^"\\\\]|\\\\.)*"|\'(?:[^\'\\\\]|\\\\.)*\'|“[^”]*”)',
                ' '
            ),
            '(?s)@pytorch(?:merge|)bot\\s+revert.*?(?:-c|--classification)[\\s =]+["\']?'
            || '(nosignal|ignoredsignal|landrace|weird|ghfirst|autorevert)'
        ) AS classification
    FROM default.issue_comment
    WHERE issue_url IN {issueUrls: Array(String)}
    GROUP BY id
) AS rc ON r.trigger_comment_id = rc.comment_id
-- A revert without a comment has no match in the LEFT JOIN, and must be kept. That gives '' here
-- with join_use_nulls = 0, and coalesce covers the NULL of the other setting.
WHERE coalesce(rc.classification, '') != 'ghfirst'
