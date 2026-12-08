import { Box, Link, Stack, Typography, useTheme } from "@mui/material";
import { BarChart } from "@mui/x-charts/BarChart";
import CostFrame from "components/tests/cost/CostFrame";
import KeyButton from "components/tests/cost/KeyButton";
import LoadError from "components/tests/LoadError";
import {
  costBackendsUrl,
  type Pricer,
  type Unit,
} from "lib/api/tests/cost/contracts";
import {
  COST_WINDOW_LABELS,
  COST_WINDOWS,
  DEFAULT_COST_WINDOW,
  type CostWindow,
} from "lib/api/tests/cost/windows";
import {
  BACKEND_DRILL_LIMIT,
  BACKEND_NAMES,
  backendTrend,
  byRunnerTime,
  EXECUTORCH_REPO,
  type Backend,
  type BackendCost,
} from "lib/tests/cost/backend";
import { useApiResource } from "lib/tests/useApiResource";
import { useMemo, useState } from "react";

const hours = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });
const dollars = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 2,
});
const formatHours = (n: number) =>
  `${n > 0 && n < 0.1 ? "<0.1" : hours.format(n)} h`;

export default function BackendTrends({
  workflows,
  pricer,
  unit,
  onUnitChange,
}: {
  workflows: readonly string[];
  pricer: Pricer | null;
  unit: Unit;
  onUnitChange: (_unit: Unit) => void;
}) {
  const theme = useTheme();
  const [window, setWindow] = useState<CostWindow>(DEFAULT_COST_WINDOW);
  const [backend, setBackend] = useState<Backend | null>(null);
  const [selectedDay, setDay] = useState("");
  const { data, isLoading, error, retry } = useApiResource<BackendCost>(
    costBackendsUrl(EXECUTORCH_REPO, workflows, window)
  );
  const trend = useMemo(
    () =>
      backendTrend(
        data?.groups ?? [],
        unit === "usd" && pricer
          ? (label, day) => pricer.rate(label, day)
          : undefined
      ),
    [data, unit, pricer]
  );
  const days = data?.days ?? [];
  const day = days.includes(selectedDay) ? selectedDay : "";
  const missingDays = days.filter((d) => !trend.byDay.has(d));
  const visibleBackends = new Set(data?.groups.map((g) => g.backend));
  const missingBackends = BACKEND_NAMES.filter((b) => !visibleBackends.has(b));
  const activeBackend =
    backend && visibleBackends.has(backend) ? backend : null;
  const selection = (data?.groups ?? []).filter(
    (g) =>
      (!activeBackend || g.backend === activeBackend) && (!day || g.day === day)
  );
  const count = selection.reduce((n, g) => n + g.count, 0);
  const jobs = selection
    .flatMap((g) => g.jobs)
    .sort(byRunnerTime)
    .slice(0, BACKEND_DRILL_LIMIT);
  const format = unit === "usd" ? dollars.format : formatHours;
  const color = (b: Backend) =>
    b === "Unclassified"
      ? theme.palette.text.secondary
      : `hsl(${Math.round(BACKEND_NAMES.indexOf(b) * 137.508) % 360}, 58%, ${
          theme.palette.mode === "dark" ? "61%" : "40%"
        })`;

  return (
    <CostFrame
      title="Trends by backend"
      note={`· ${
        workflows.length === 0
          ? "all workflows"
          : `${workflows.length} selected workflow${
              workflows.length === 1 ? "" : "s"
            }`
      }`}
      loading={isLoading}
      keys={
        <Stack direction="row" gap={0.75} flexWrap="wrap">
          {COST_WINDOWS.map((w) => (
            <KeyButton
              key={w}
              title={`Last ${COST_WINDOW_LABELS[w]} (UTC)`}
              active={window === w}
              onClick={() => setWindow(w)}
            >
              {COST_WINDOW_LABELS[w]}
            </KeyButton>
          ))}
          <KeyButton
            title="Runner-hours"
            active={unit === "hours"}
            onClick={() => onUnitChange("hours")}
          >
            Hours
          </KeyButton>
          <KeyButton
            title={
              pricer
                ? "Estimate using loaded rates"
                : "Load a rates file to estimate cost"
            }
            active={unit === "usd"}
            disabled={!pricer}
            onClick={() => onUnitChange("usd")}
          >
            Est. $
          </KeyButton>
        </Stack>
      }
    >
      <Stack spacing={1}>
        <Typography variant="body2" color="text.secondary">
          Completed CI jobs on a runner, including builds and jobs without test
          reports. Time excludes the queue and adds up across parallel jobs.
          Attribution uses job and workflow names; shared or ambiguous jobs are
          Unclassified.
        </Typography>
        {error !== undefined && (
          <LoadError
            what="the backend trend"
            error={error}
            onRetry={() => void retry()}
          />
        )}
        {data?.limited ? (
          <Typography role="status">
            Too many jobs to show complete totals. Select a shorter window.
          </Typography>
        ) : data && data.groups.length === 0 ? (
          <Typography role="status">
            No reported job data for this window and workflow scope.
          </Typography>
        ) : (
          data && (
            <>
              {trend.ranked.length > 0 ? (
                <BarChart
                  height={245}
                  skipAnimation
                  hideLegend
                  title={
                    unit === "usd"
                      ? "Estimated USD by backend and UTC day"
                      : "Runner-hours by backend and UTC day"
                  }
                  xAxis={[
                    {
                      scaleType: "band",
                      data: days,
                      valueFormatter: (d) => String(d).slice(5),
                    },
                  ]}
                  yAxis={[{ width: 64 }]}
                  grid={{ horizontal: true }}
                  series={trend.ranked.map(([b]) => ({
                    id: b,
                    label: b,
                    stack: "backends",
                    color: color(b),
                    data: days.map((d) => trend.byDay.get(d)?.get(b) ?? null),
                    valueFormatter: (v) => (v === null ? null : format(v)),
                  }))}
                  onItemClick={(_, item) => {
                    setBackend(item.seriesId as Backend);
                    setDay(days[item.dataIndex]);
                  }}
                />
              ) : (
                <Typography role="status">
                  No rates for the jobs in this window.
                </Typography>
              )}
              {unit === "usd" && (
                <Typography variant="body2" color="text.secondary">
                  Estimated, not billed.{" "}
                  {trend.unpricedHours > 0 &&
                    `${formatHours(
                      trend.unpricedHours
                    )} excluded because rates are missing.`}
                </Typography>
              )}
              {missingDays.length > 0 && (
                <Typography variant="body2" color="text.secondary">
                  No reported job data: {missingDays.join(", ")} (UTC).
                </Typography>
              )}
              {missingBackends.length > 0 && (
                <Typography variant="body2" color="text.secondary">
                  No reported job data in scope: {missingBackends.join(", ")}.
                </Typography>
              )}
              <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.75 }}>
                <KeyButton
                  active={activeBackend === null}
                  title="Show jobs across all backends"
                  onClick={() => setBackend(null)}
                >
                  All backends
                </KeyButton>
                {[
                  ...trend.ranked.map(([b]) => b),
                  ...[...visibleBackends]
                    .filter(
                      (b) => !trend.ranked.some(([ranked]) => ranked === b)
                    )
                    .sort(),
                ].map((b) => {
                  const value = trend.ranked.find(
                    ([ranked]) => ranked === b
                  )?.[1];
                  return (
                    <KeyButton
                      key={b}
                      active={activeBackend === b}
                      title={`Show ${b} jobs`}
                      onClick={() => {
                        setBackend(b);
                        setDay("");
                      }}
                    >
                      <Box
                        component="span"
                        aria-hidden
                        sx={{
                          bgcolor: color(b),
                          width: 9,
                          height: 9,
                          mr: 0.75,
                          borderRadius: 0.5,
                        }}
                      />
                      {b} · {value === undefined ? "No rates" : format(value)}
                    </KeyButton>
                  );
                })}
              </Box>
              <Typography component="h3" variant="subtitle2" sx={{ pt: 0.5 }}>
                Longest jobs · {activeBackend ?? "All backends"}
              </Typography>
              <Box component="label" sx={{ typography: "body2" }}>
                Day (UTC){" "}
                <Box
                  component="select"
                  value={day}
                  onChange={(e) => setDay(e.target.value)}
                  sx={{ color: "text.primary", bgcolor: "background.paper" }}
                >
                  <option value="">Whole window</option>
                  {days.map((d) => (
                    <option key={d}>{d}</option>
                  ))}
                </Box>
              </Box>
              <Typography variant="body2" color="text.secondary">
                {count === 0
                  ? "No reported jobs for this selection."
                  : `Showing ${
                      jobs.length
                    } of ${count.toLocaleString()} jobs by runner time.`}
              </Typography>
              {jobs.length > 0 && (
                <Box
                  component="ul"
                  sx={{
                    m: 0,
                    pl: 2.5,
                    typography: "body2",
                    overflowWrap: "anywhere",
                  }}
                >
                  {jobs.map((j) => (
                    <li key={j.id}>
                      <Link
                        href={`https://github.com/${EXECUTORCH_REPO}/actions/runs/${j.run_id}/job/${j.id}`}
                      >
                        {j.name}
                      </Link>
                      {" · "}
                      {formatHours(j.runner_ms / 3_600_000)} ·{" "}
                      {j.workflow || "Unknown workflow"}
                    </li>
                  ))}
                </Box>
              )}
            </>
          )
        )}
      </Stack>
    </CostFrame>
  );
}
