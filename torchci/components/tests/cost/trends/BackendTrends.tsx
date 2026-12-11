import { Box, Typography } from "@mui/material";
import BackendHistogram from "components/tests/BackendHistogram";
import CostFrame from "components/tests/cost/CostFrame";
import LoadError from "components/tests/LoadError";
import { costBackendsUrl } from "lib/api/tests/cost/contracts";
import type { BackendCost, BackendRepo } from "lib/tests/cost/backend";
import { useApiResource } from "lib/tests/useApiResource";
import { useEffect, useRef, useState } from "react";

export default function BackendTrends({
  repo,
  workflows,
  scope,
}: {
  repo: BackendRepo;
  workflows: string[];
  scope: string;
}) {
  const panel = useRef<HTMLElement>(null);
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    if (visible || !panel.current) return;
    if (typeof IntersectionObserver === "undefined") {
      setVisible(true);
      return;
    }
    // Prefetch before the footer scrolls into view without competing with
    // the main Cost charts on the first page load.
    const observer = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) setVisible(true);
      },
      { rootMargin: "200px" }
    );
    observer.observe(panel.current);
    return () => observer.disconnect();
  }, [visible]);
  const url = visible ? costBackendsUrl(repo, workflows) : null;
  const { data, isLoading, error, retry } = useApiResource<BackendCost>(url);
  return (
    <Box component="section" ref={panel} aria-label="Backend runner-hours">
      <CostFrame
        title="Backend runner-hours"
        note={`· last 7 full days (UTC) · ${scope}`}
        loading={isLoading}
      >
        <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
          Completed CI jobs, including builds and jobs without test reports.
          Runner-hours exclude queue time. Shared CI is repo-wide work;
          Unclassified jobs have no clear backend.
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
    </Box>
  );
}
