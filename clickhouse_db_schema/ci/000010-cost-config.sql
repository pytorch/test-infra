-- noqa: disable=CP05,LT01
-- The ci_cost/ config files as alerts read them: each sync
-- (python3 -m torchci.ci_cost sync) inserts every file, changed or not, in one
-- INSERT, one row per file. Readers take the single latest synced_at and
-- check that its rows are complete and that json hashes to sha256. Rows are
-- never updated: a revert is a newer sync of the older bytes.
CREATE TABLE cost_config
(
    -- When the sync ran (UTC): every file of one sync shares it.
    synced_at DateTime64(3, 'UTC'),
    -- The test-infra commit the files were read at, all 40 hex digits.
    git_sha String,
    -- The pull request in git_sha's subject, "... (#NNNN)" as a squash
    -- merge writes it; NULL when there is none.
    pull_request Nullable(UInt32),
    -- The file's name under ci_cost/: 'owner-growth.json' or
    -- 'runner-label-buckets.json'.
    file LowCardinality(String),
    -- The sha256 of json's bytes, 64 lowercase hex digits.
    sha256 String,
    -- The file, byte for byte.
    json String CODEC(ZSTD(3))
)
ENGINE = MergeTree
ORDER BY (synced_at, file);
