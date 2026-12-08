-- How each of the PR review agent's inline findings relates to the PR's change, as labelled by a judge model
-- that reads the diff (pytorch/ciforge scripts/pr_review_eval/feedback/relevance.py). One row per finding;
-- re-judging a finding replaces its row, the newest `judged_at` wins. `label` is introduced, exposed,
-- preexisting, unrelated or process (or missing when the judge skipped it); preexisting and unrelated are
-- off-topic. Join on comment_id with misc.pr_review_finding_reactions or default.pull_request_review_comment.
--
-- Column order must match the schema string in
-- aws/lambda/clickhouse-replicator-s3/lambda_function.py: the replicator
-- inserts positionally, so a column added to one side shifts every later value.
CREATE TABLE misc.pr_review_finding_relevance
(
    `schema_version` UInt16,
    `judged_at` DateTime64(3),
    `repo` LowCardinality(String),
    `pr_number` Int64,
    `comment_id` Int64,
    `review_id` Int64,
    `comment_url` String,
    `path` String,
    `finding_created_at` DateTime64(3),
    `reviewed_sha` String,
    `blocking` Bool,
    `label` LowCardinality(String),
    `reason` String,
    `judge_model` LowCardinality(String),

    `_meta` Tuple(bucket String, key String),
    `_inserted_at` DateTime MATERIALIZED now()
)
ENGINE = SharedReplacingMergeTree('/clickhouse/tables/{uuid}/{shard}', '{replica}', judged_at)
ORDER BY (repo, pr_number, comment_id)
SETTINGS index_granularity = 8192
