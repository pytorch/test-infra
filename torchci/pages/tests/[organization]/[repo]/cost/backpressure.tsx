import BackpressureBody, {
  type MachinesState,
} from "components/tests/cost/backpressure/BackpressureBody";
import { costTrendDaysUrl, todayUtc } from "lib/api/tests/cost/contracts";
import type { CostTrend } from "lib/api/tests/cost/types";
import {
  DEFAULT_TREND_SPLIT,
  type TrendSplit,
} from "lib/api/tests/cost/windows";
import { otherSplit } from "lib/tests/cost/backpressure/compare";
import type { MachinesInput } from "lib/tests/cost/backpressure/machines";
import { resolveBpQuery, useBpUrl } from "lib/tests/cost/backpressure/urlState";
import { trendPeriods } from "lib/tests/cost/backpressure/view";
import { costApiUrl } from "lib/tests/cost/query";
import { useCostTrend, useRunnerHours } from "lib/tests/cost/useCost";
import Head from "next/head";
import { useRouter } from "next/router";
import { useEffect, useMemo, useState } from "react";

// An answer kept while another loads is replayed only under its own split.
const ofSplit = (
  trend: CostTrend | undefined,
  split: TrendSplit
): CostTrend | undefined =>
  trend !== undefined && (trend.split ?? DEFAULT_TREND_SPLIT) === split
    ? trend
    : undefined;

// The backpressure simulator, an experimental child of the cost page (not
// linked from it yet): the sustained and surge backpressure rules
// replayed in the browser on the push:main runner-hours per commit of one
// day-rollup trend request, split by occupancy unless the URL asks for the
// test-time share. The other split's trend is asked for only while the
// Alerts view compares the splits. The machines list (the cost answer's)
// is asked for on the first machine view (a machine grain or breakdown,
// the results by grain, the buckets' machine tree) only and kept for the
// session. Every choice lives in the URL (useBpUrl). Not for search
// engines.
export default function Page() {
  const router = useRouter();
  const { organization, repo: repoName } = router.query;
  const repo =
    typeof organization === "string" && typeof repoName === "string"
      ? `${organization}/${repoName}`
      : undefined;
  const query = useMemo(() => resolveBpQuery(router.query), [router.query]);
  const write = useBpUrl();

  const periods = trendPeriods(todayUtc());
  const trendUrl = repo
    ? costTrendDaysUrl(repo, [], periods, query.split)
    : null;
  const trend = useCostTrend(trendUrl);
  // After a switch, the page waits for the new split's answer.
  const shown = ofSplit(trend.trend, query.split);
  const other = otherSplit(query.split);
  const compareUrl =
    repo && query.compare && query.tab === "alerts"
      ? costTrendDaysUrl(repo, [], periods, other)
      : null;
  const compared = useCostTrend(compareUrl);

  const machineView =
    query.grain === "machine" ||
    query.grains ||
    query.breakdown === "machine" ||
    (query.tab === "buckets" && query.tree === "machine");
  const [wantMachines, setWantMachines] = useState(false);
  useEffect(() => {
    if (machineView) setWantMachines(true);
  }, [machineView]);
  const cost = useRunnerHours(
    wantMachines && repo ? costApiUrl(repo, "7d") : null
  );
  const [snapshot, setSnapshot] = useState<MachinesInput | null>(null);
  useEffect(() => {
    if (snapshot === null && cost.runnerHours !== undefined)
      setSnapshot({
        machines: cost.runnerHours.machines,
        rows: cost.runnerHours.rows,
      });
  }, [snapshot, cost.runnerHours]);
  const machines: MachinesState = {
    status:
      snapshot !== null
        ? "ready"
        : cost.error !== undefined
        ? "error"
        : wantMachines
        ? "loading"
        : "idle",
    input: snapshot,
    error: cost.error,
    retry: () => void cost.retry(),
  };

  return (
    <>
      <Head>
        <meta name="robots" content="noindex" />
      </Head>
      <BackpressureBody
        repo={repo}
        trend={shown}
        trendLoading={trendUrl !== null && trend.isLoading}
        trendError={trend.error}
        onRetryTrend={() => void trend.retry()}
        machines={machines}
        compare={{
          trend: ofSplit(compared.trend, other),
          loading: compareUrl !== null && compared.isLoading,
          error: compared.error,
          retry: () => void compared.retry(),
        }}
        query={query}
        onChange={write}
      />
    </>
  );
}
