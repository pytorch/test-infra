-- noqa: disable=CP05,LT01
-- Manual migration; stop collector writes while copying and exchanging tables.
-- The replacement key changes, so adding the column alone is insufficient.
-- Execute through the INSERT first, verify the copy, then execute the EXCHANGE.
-- No table is dropped: after EXCHANGE the migration table retains the old data.
ALTER TABLE misc.release_artifact_observation
    ADD COLUMN IF NOT EXISTS variant LowCardinality(String) DEFAULT '';

CREATE TABLE misc.release_artifact_observation_identity_migration
AS misc.release_artifact_observation
ENGINE = SharedReplacingMergeTree('/clickhouse/tables/{uuid}/{shard}', '{replica}', observed_at)
ORDER BY (release, channel, rc, source, package_type, project, accelerator, python, os, arch, variant, run_id);

INSERT INTO misc.release_artifact_observation_identity_migration
(
    release, channel, rc, package_type, project, accelerator, python, os, arch,
    variant, verdict, expected_url, observed_url, http_status, size_bytes,
    previous_size_bytes, vs_previous_pct, source, run_id, run_url, observed_at
)
SELECT
    release, channel, rc, package_type, project, accelerator, python, os, arch,
    if(
        variant != '',
        variant,
        multiIf(
            package_type = 'docker',
            extract(if(observed_url != '', observed_url, expected_url), '(cudnn[0-9]+-(?:runtime|devel))'),
            package_type = 'libtorch'
                AND position(if(observed_url != '', observed_url, expected_url), 'libtorch-macos-') = 0,
            extract(
                decodeURLComponent(if(observed_url != '', observed_url, expected_url)),
                'libtorch-(?:win-(?:arm64-)?)?(.+?)-[0-9]+\\.[0-9]+\\.[0-9]+(?:\\+[^/]+)?\\.zip'
            ),
            ''
        )
    ) AS variant,
    verdict, expected_url, observed_url, http_status, size_bytes,
    previous_size_bytes, vs_previous_pct, source, run_id, run_url, observed_at
FROM misc.release_artifact_observation;

-- Verify the copied rows and normalized variants before proceeding.
SELECT release, source, variant, count()
FROM misc.release_artifact_observation_identity_migration
GROUP BY release, source, variant
ORDER BY release, source, variant;

EXCHANGE TABLES
    misc.release_artifact_observation
    AND misc.release_artifact_observation_identity_migration;
