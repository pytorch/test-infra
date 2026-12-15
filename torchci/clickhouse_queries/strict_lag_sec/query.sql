-- ORDER BY sort key head_commit.'timestamp' with virtual_row stops at the
-- first matching push and skips parts that cannot hold a newer one.
WITH master AS (
    SELECT push.head_commit.'timestamp' AS master
    FROM
        push
    WHERE
        push.ref = {head: String }
        AND push.repository.owner.name = {owner: String }
        AND push.repository.name = {repo: String }
        AND push.head_commit.id != ''
    ORDER BY
        push.head_commit.'timestamp' DESC
    LIMIT
        1
),

strict AS (
    SELECT push.head_commit.'timestamp' AS strict
    FROM
        push
    WHERE
        push.ref = 'refs/heads/viable/strict'
        AND push.repository.owner.name = {owner: String }
        AND push.repository.name = {repo: String }
        AND push.head_commit.id != ''
    ORDER BY
        push.head_commit.'timestamp' DESC
    LIMIT
        1
)

SELECT DATE_DIFF('second', strict, master) AS strict_lag_sec
FROM
    master,
    strict
SETTINGS read_in_order_use_virtual_row = 1
