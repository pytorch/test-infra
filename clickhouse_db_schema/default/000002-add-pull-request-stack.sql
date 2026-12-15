-- noqa: disable=CP05,LT01
-- GitHub's pull_request webhook payload carries the PR's native stack, and
-- torchci already stores it in DynamoDB; without this column the replicator's
-- JSONEachRow insert skips it. A PR in no stack has stack: null, which, like a
-- row written before this column existed, reads as the empty tuple.
ALTER TABLE pull_request
ADD COLUMN IF NOT EXISTS `stack` Tuple(
    base Tuple(ref String, sha String),
    id Int64,
    number Int64,
    position Int64,
    size Int64
)
COMMENT 'GitHub-native stack: base.ref is its trunk; empty when the PR is in no stack or the row predates this column';
