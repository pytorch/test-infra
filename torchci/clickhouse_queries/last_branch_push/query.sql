-- Elapsed seconds since the last commit was pushed to pytorch/pytorch's main branch
-- ORDER BY sort key head_commit.'timestamp' with virtual_row stops at the
-- first matching push and skips parts that cannot hold a newer one.

SELECT
    DATE_DIFF('second', push.head_commit.'timestamp', CURRENT_TIMESTAMP())
        AS push_seconds_ago
FROM
    push
WHERE
    push.ref = { branch : String }
    AND push.repository.owner.name = 'pytorch'
    AND push.repository.name = 'pytorch'
ORDER BY
    push.head_commit.'timestamp' DESC
LIMIT
    1
SETTINGS read_in_order_use_virtual_row = 1
