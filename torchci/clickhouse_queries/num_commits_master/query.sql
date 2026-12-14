SELECT SUM(LENGTH(p.commits)) AS num
FROM (
    SELECT commits
    FROM
        push
    WHERE
        repository.full_name = 'pytorch/pytorch'
        AND ref = 'refs/heads/main'
        AND head_commit.'timestamp' >= {startTime: DateTime64(3)}
        AND head_commit.'timestamp' < {stopTime: DateTime64(3)}
    -- A push the webhook delivered twice is one push. The two rows differ
    -- only in dynamoKey, which is in the table's sort key, so FINAL keeps both
    LIMIT 1 BY ref, before, after
) p
