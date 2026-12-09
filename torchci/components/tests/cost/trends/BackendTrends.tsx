import { Typography } from "@mui/material";
import BackendHistogram from "components/tests/BackendHistogram";
import CostFrame from "components/tests/cost/CostFrame";
import LoadError from "components/tests/LoadError";
import { costBackendsUrl } from "lib/api/tests/cost/contracts";
import type { BackendCost, BackendRepo } from "lib/tests/cost/backend";
import { useApiResource } from "lib/tests/useApiResource";
import { useState } from "react";

export default function BackendTrends({
  repo,
  workflows,
  scope,
}: {
  repo: BackendRepo;
  workflows: string[];
  scope: string;
}) {
  const [open, setOpen] = useState(false);
  const url = open ? costBackendsUrl(repo, workflows) : null;
  const { data, isLoading, error, retry } = useApiResource<BackendCost>(url);
  return (
    <CostFrame
      title="Backend runner-hours"
      note={`· last 7 full days (UTC) · ${scope}`}
      open={open}
      onOpenChange={setOpen}
      loading={isLoading}
    >
      <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
        Completed CI jobs, including builds and jobs without test reports.
        Runner-hours exclude queue time; parallel jobs add up.
      </Typography>
      {error !== undefined && (
        <LoadError
          what="backend runner-hours"
          error={error}
          onRetry={() => void retry()}
        />
      )}
      {data &&
        (data.groups.length === 0 ? (
          <Typography role="status">
            No completed jobs reported for this scope.
          </Typography>
        ) : (
          <BackendHistogram
            key={url}
            repo={repo}
            groups={data.groups}
            days={data.days}
          />
        ))}
    </CostFrame>
  );
}
