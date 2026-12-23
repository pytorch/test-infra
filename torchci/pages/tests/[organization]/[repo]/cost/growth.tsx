import { Box, useTheme } from "@mui/material";
import CostTabs from "components/tests/cost/CostTabs";
import GrowthPanel from "components/tests/cost/growth/GrowthPanel";
import {
  HUB_KEY_GAP,
  HUB_KEY_PADDING,
  HUB_KEY_VALUE_WEIGHT,
  HUB_SELECT_HEIGHT,
  hubKeyFrameSx,
} from "components/tests/HubSelect";
import HubTabs from "components/tests/HubTabs";
import LoadError from "components/tests/LoadError";
import PageColumn from "components/tests/PageColumn";
import {
  addDays,
  costTrendDaysUrl,
  current,
  type Day,
  todayUtc,
  trendEcho,
} from "lib/api/tests/cost/contracts";
import type { CostTrend } from "lib/api/tests/cost/types";
import {
  growthCalendar,
  growthFetchDays,
  lastWholeDay,
} from "lib/tests/cost/growth";
import {
  type GrowthQuery,
  growthUrlWriter,
  type GrowthUrlWriter,
  resolveGrowthQuery,
} from "lib/tests/cost/growthUrl";
import type { CostRouter } from "lib/tests/cost/urlState";
import { useCostTrend } from "lib/tests/cost/useCost";
import Router, { useRouter } from "next/router";
import { useEffect, useMemo, useRef, useState } from "react";

let shared: GrowthUrlWriter | null = null;

// The tab's URL writer: one per app, so every patch made in a tick shares
// one write.
function useGrowthUrl(): GrowthUrlWriter {
  if (shared === null)
    shared = growthUrlWriter(Router as unknown as CostRouter);
  return shared;
}

// The cost page's Growth view: the hub's row (HubTabs) with the one fact
// that scopes everything under it, push:main hours per commit, then the
// cost views' sub-tabs (CostTabs, Growth here) and one panel (GrowthPanel)
// on one trend request: rollup=day over every workflow, as many days as
// the view needs (growth.ts growthFetchDays: the days shown, back to the
// baseline's first day, and to January 1 once the baseline editor has
// asked for its Year to date value). Only an answer for the request made
// now counts: while a new one settles, or after it failed, the last one
// stays, drawn with the choices it was asked for (dimmed unless they are
// the URL's). The choices live in the URL (growthUrl.ts), each left off at
// its default.
export default function Page() {
  const router = useRouter();
  const { organization, repo: repoName } = router.query;
  const repo =
    typeof organization === "string" && typeof repoName === "string"
      ? `${organization}/${repoName}`
      : undefined;
  const query = useMemo(() => resolveGrowthQuery(router.query), [router.query]);
  const write = useGrowthUrl();
  // Once the editor has asked for Year to date, the request keeps reaching
  // January 1 of the last whole day's year then.
  const [yearToDate, setYearToDate] = useState<Day | null>(null);
  const trendUrl = repo
    ? costTrendDaysUrl(
        repo,
        [],
        growthFetchDays(todayUtc(), { ...query, yearToDate })
      )
    : null;
  const trend = useCostTrend(trendUrl);
  const now = current(trend.trend, trendUrl, trendEcho);
  const kept = useRef<{ answer: CostTrend; query: GrowthQuery } | null>(null);
  useEffect(() => {
    if (now !== undefined) kept.current = { answer: now, query };
  });
  const last =
    now === undefined && kept.current?.answer.repo === repo
      ? kept.current
      : null;
  const answer = now ?? last?.answer;
  return (
    <PageColumn>
      <Box>
        <HubTabs repo={repo} current="cost">
          <PushMainKey />
        </HubTabs>
        <CostTabs repo={repo} current="growth" />
      </Box>
      <GrowthPanel
        answer={answer}
        answerQuery={last?.query}
        loading={trendUrl !== null && now === undefined && !trend.error}
        query={query}
        onChange={(patch, options) => write(patch, options)}
        onEditing={(open) => {
          if (!open || answer === undefined) return;
          const day =
            lastWholeDay(growthCalendar(answer)) ?? addDays(todayUtc(), -1);
          setYearToDate((asked) => asked ?? day);
        }}
      />
      {trend.error !== undefined && (
        <LoadError
          what="the trend"
          error={trend.error}
          onRetry={() => void trend.retry()}
        />
      )}
    </PageColumn>
  );
}

// The view's scope in the hub's row, read and not pressed: a key's frame
// (HubSelect's, as "Workflows All" beside the cost page's tabs) holding
// "push:main · per commit", without a chevron.
function PushMainKey() {
  const theme = useTheme();
  const frame = hubKeyFrameSx(theme, false);
  return (
    <Box
      component="span"
      title="Runner-hours of jobs triggered by pushes to main, per commit pushed to main, over every workflow"
      sx={{
        ...frame,
        "&:hover": {},
        display: "inline-flex",
        alignItems: "center",
        flex: "none",
        height: HUB_SELECT_HEIGHT,
        px: HUB_KEY_PADDING,
        gap: HUB_KEY_GAP,
        cursor: "default",
      }}
    >
      <Box component="span" sx={{ fontWeight: HUB_KEY_VALUE_WEIGHT }}>
        push:main
      </Box>
      <Box component="span" sx={{ color: "text.secondary" }}>
        · per commit
      </Box>
    </Box>
  );
}
