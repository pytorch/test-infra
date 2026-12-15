select
    min(
        DATE_DIFF('second', job.created_at, CURRENT_TIMESTAMP())
    ) as last_success_seconds_ago
from
    -- No final because info is unlikely to change after conclusion gets set
    default .workflow_job job
-- Few rows have these names: read the name first, and the other columns
-- only around the rows that have one
prewhere
    job.name in {jobNames: Array(String) }
where
    job.conclusion = 'success'
    and job.head_branch = 'main'
    and job.html_url like '%/pytorch/pytorch/%' -- proxy for workflow.repository.'full_name' = 'pytorch/pytorch'
    and job.started_at > now() - interval 60 day
group by
    job.head_sha
having
    count(distinct job.name) >= LENGTH({jobNames: Array(String) })
order by
    last_success_seconds_ago
limit
    1
