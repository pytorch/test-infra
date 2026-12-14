WITH day_info AS (
    SELECT
        day,
        max(timestamp) AS last_capture,
        lagInFrame(day, 1, day) OVER (
            ORDER BY
                day ASC ROWS BETWEEN UNBOUNDED PRECEDING
                AND UNBOUNDED FOLLOWING
        ) AS prev_day,
        leadInFrame(day, 1, day) OVER (
            ORDER BY
                day ASC ROWS BETWEEN UNBOUNDED PRECEDING
                AND UNBOUNDED FOLLOWING
        ) AS next_day
    FROM
        misc.disabled_tests_historical
    WHERE
        day >= {startTime: DateTime64(3) }
        AND day <= {stopTime: DateTime64(3) }
    GROUP BY
        day
),
tests AS (
    SELECT
        DISTINCT t.day AS day,
        t.name AS name,
        d.prev_day AS prev_day,
        d.next_day AS next_day
    FROM
        misc.disabled_tests_historical t
        JOIN day_info d ON d.day = t.day
        JOIN (
            SELECT
                number,
                html_url,
                labels.name AS label_names
            FROM default .issues
            WHERE
                number IN (
                    SELECT issueNumber
                    FROM misc.disabled_tests_historical
                    WHERE
                        day >= {startTime: DateTime64(3) }
                        AND day <= {stopTime: DateTime64(3) }
                )
        ) i ON i.number = t.issueNumber
    WHERE
        -- Use only the day's last capture so re-enabled tests drop out.
        t.timestamp = d.last_capture
        AND t.day >= {startTime: DateTime64(3) }
        AND t.day <= {stopTime: DateTime64(3) }
        AND (
            {platform: String } = ''
            OR arrayExists(
                x -> x LIKE CONCAT('%', {platform: String }, '%'),
                t.platforms
            )
        )
        AND (
            {label: String } = ''
            OR has(i.label_names, {label: String })
        )
        AND (
            {triaged: String } = ''
            OR (
                {triaged: String } = 'yes'
                AND has(i.label_names, 'triaged')
            )
            OR (
                {triaged: String } = 'no'
                AND NOT has(i.label_names, 'triaged')
            )
        )
        AND i.html_url LIKE '%pytorch/pytorch%'
),
test_neighbours AS (
    SELECT
        day,
        name,
        prev_day,
        next_day,
        lagInFrame(day, 1) OVER (
            PARTITION BY name
            ORDER BY
                day ASC ROWS BETWEEN UNBOUNDED PRECEDING
                AND UNBOUNDED FOLLOWING
        ) AS name_prev_day,
        leadInFrame(day, 1) OVER (
            PARTITION BY name
            ORDER BY
                day ASC ROWS BETWEEN UNBOUNDED PRECEDING
                AND UNBOUNDED FOLLOWING
        ) AS name_next_day
    FROM
        tests
),
-- New if absent on prev_day, deleted on next_day if absent then (boundary
-- days reference themselves). Empty name '' always counts as both.
counts AS (
    SELECT
        e.1 AS counted_day,
        sum(e.2) AS curr,
        sum(e.3) AS new,
        sum(e.4) AS deleted
    FROM
        test_neighbours
        ARRAY JOIN [
            (
                day,
                1,
                toUInt8(
                    name = ''
                    OR NOT (prev_day = day OR name_prev_day = prev_day)
                ),
                0
            ),
            (
                next_day,
                0,
                0,
                toUInt8(
                    name = ''
                    OR NOT (next_day = day OR name_next_day = next_day)
                )
            )
        ] AS e
    GROUP BY
        counted_day
)
SELECT
    d.day AS day,
    c.curr AS count,
    c.new AS new,
    c.deleted AS deleted
FROM
    day_info d
    LEFT JOIN counts c ON c.counted_day = d.day
ORDER BY
    day
