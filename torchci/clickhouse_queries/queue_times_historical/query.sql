SELECT
    DATE_TRUNC(
        {granularity: String},
        q.time
    ) AS granularity_bucket,
    /* misnomer, this is the max queue time, not the avg queue time */
    AVG(q.avg_queue_s) AS avg_queue_s,
    /* peak snapshot queue time in the bucket (AVG above evens out peaks) */
    MAX(q.avg_queue_s) AS max_queue_s,
    q.machine_type
FROM
    default.queue_times_historical q
WHERE
    q.time >= {startTime: DateTime64(9)}
    AND q.time < {stopTime: DateTime64(9)}
GROUP BY
    granularity_bucket,
    q.machine_type
HAVING
    /* filter weird GH API bugs: defaults to 5 in params.json; /metrics passes
       0 so machine types shown in the queue table appear in history too */
    AVG(q.count) > {minQueuedJobs: Int64}
ORDER BY
    granularity_bucket ASC
