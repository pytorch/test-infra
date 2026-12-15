import {
  Box,
  FormControl,
  InputLabel,
  Link,
  MenuItem,
  Select,
  SelectChangeEvent,
  Skeleton,
  Stack,
  Tab,
  Tabs,
  Typography,
} from "@mui/material";
import {
  seriesWithInterpolatedTimes,
  TimeSeriesPanelWithData,
} from "components/metrics/panels/TimeSeriesPanel";
import dayjs from "dayjs";
import utc from "dayjs/plugin/utc";
import { fetcherHandleError } from "lib/GeneralUtils";
import { CRCR_TIME_RANGES } from "lib/crcr/timeRanges";
import Head from "next/head";
import NextLink from "next/link";
import { useMemo, useState } from "react";
import useSWR from "swr";
dayjs.extend(utc);

type MetricsTab = "pr" | "nightly";

interface SuccessRateRow {
  day: string;
  repo: string;
  successes: number;
  failures: number;
  timed_out: number;
  total: number;
  pass_rate: number;
}

function PassRateChart({
  data,
  days,
}: {
  data: SuccessRateRow[];
  days: number;
}) {
  const startTime = dayjs.utc().subtract(days, "day").startOf("day");
  const stopTime = dayjs.utc().endOf("day");

  const series = seriesWithInterpolatedTimes(
    data,
    startTime,
    stopTime,
    "day",
    "repo",
    "day",
    "pass_rate",
    true,
    true,
    "name",
    "line"
  );

  return (
    <Box sx={{ height: 420 }}>
      <TimeSeriesPanelWithData
        data={data}
        series={series}
        title="Pass Rate Over Time"
        groupByFieldName="repo"
        yAxisRenderer={(v: number) => `${(v * 100).toFixed(0)}%`}
        yAxisLabel="Pass Rate"
        additionalOptions={{
          yAxis: { min: 0, max: 1 },
        }}
        useUTC
      />
    </Box>
  );
}

function FailuresChart({
  data,
  days,
}: {
  data: SuccessRateRow[];
  days: number;
}) {
  const startTime = dayjs.utc().subtract(days, "day").startOf("day");
  const stopTime = dayjs.utc().endOf("day");

  const series = seriesWithInterpolatedTimes(
    data,
    startTime,
    stopTime,
    "day",
    "repo",
    "day",
    "failures",
    true,
    false,
    "name",
    "stacked_bar"
  );

  return (
    <Box sx={{ height: 420 }}>
      <TimeSeriesPanelWithData
        data={data}
        series={series}
        title="Failures Over Time"
        groupByFieldName="repo"
        yAxisRenderer={(v: number) => String(Math.round(v))}
        yAxisLabel="Failures"
        useUTC
      />
    </Box>
  );
}

function TotalJobsChart({
  data,
  days,
}: {
  data: SuccessRateRow[];
  days: number;
}) {
  const startTime = dayjs.utc().subtract(days, "day").startOf("day");
  const stopTime = dayjs.utc().endOf("day");

  const series = seriesWithInterpolatedTimes(
    data,
    startTime,
    stopTime,
    "day",
    "repo",
    "day",
    "total",
    true,
    false,
    "name",
    "stacked_bar"
  );

  return (
    <Box sx={{ height: 420 }}>
      <TimeSeriesPanelWithData
        data={data}
        series={series}
        title="Total Jobs Over Time"
        groupByFieldName="repo"
        yAxisRenderer={(v: number) => String(Math.round(v))}
        yAxisLabel="Total Jobs"
        useUTC
      />
    </Box>
  );
}

function MetricsCharts({
  data,
  days,
  error,
  eventSuffix,
}: {
  data: SuccessRateRow[] | undefined;
  days: number;
  error: Error | undefined;
  eventSuffix: string;
}) {
  const visibleData = useMemo(() => {
    if (!data) return data;

    const startTime = dayjs.utc().subtract(days, "day").startOf("day");
    const stopTime = dayjs.utc().endOf("day");

    return data.filter((row) => {
      if (typeof row.day !== "string") return false;

      const day = dayjs.utc(row.day);
      return (
        day.isValid() &&
        (day.isAfter(startTime) || day.isSame(startTime)) &&
        (day.isBefore(stopTime) || day.isSame(stopTime))
      );
    });
  }, [data, days]);

  const repos = useMemo(() => {
    if (!visibleData) return [];
    return [...new Set(visibleData.map((r) => r.repo))].sort();
  }, [visibleData]);

  const isLoading = !data && !error;

  return (
    <>
      {error && (
        <Typography color="error">
          {error.message || "Failed to load metrics data"}
        </Typography>
      )}

      {isLoading && (
        <Stack spacing={2}>
          <Skeleton variant="rectangular" height={420} />
          <Skeleton variant="rectangular" height={420} />
        </Stack>
      )}

      {visibleData && (
        <Stack spacing={3}>
          <PassRateChart data={visibleData} days={days} />
          <FailuresChart data={visibleData} days={days} />
          <TotalJobsChart data={visibleData} days={days} />
        </Stack>
      )}

      {visibleData && repos.length > 0 && (
        <Box>
          <Typography variant="subtitle2" color="text.secondary" gutterBottom>
            Repos in view ({repos.length}):
          </Typography>
          <Box sx={{ display: "flex", gap: 1, flexWrap: "wrap" }}>
            {repos.map((repo) => (
              <NextLink
                key={repo}
                href={`/crcr/${repo}${eventSuffix}`}
                passHref
                legacyBehavior
              >
                <Link
                  underline="hover"
                  sx={{
                    fontSize: "0.85rem",
                    px: 1,
                    py: 0.25,
                    bgcolor: "action.hover",
                    borderRadius: 1,
                  }}
                >
                  {repo}
                </Link>
              </NextLink>
            ))}
          </Box>
        </Box>
      )}
    </>
  );
}

export default function CrcrMetricsPage() {
  const [days, setDays] = useState(30);
  const [activeTab, setActiveTab] = useState<MetricsTab>("pr");

  const prUrl = `/api/clickhouse/crcr_success_rate?parameters=${encodeURIComponent(
    JSON.stringify({ days: String(days), event_type: "pull_request" })
  )}`;
  const { data: prData, error: prError } = useSWR<SuccessRateRow[]>(
    prUrl,
    fetcherHandleError,
    { refreshInterval: 5 * 60_000 }
  );

  const nightlyUrl = `/api/clickhouse/crcr_success_rate?parameters=${encodeURIComponent(
    JSON.stringify({ days: String(days), event_type: "nightly" })
  )}`;
  const { data: nightlyData, error: nightlyError } = useSWR<SuccessRateRow[]>(
    nightlyUrl,
    fetcherHandleError,
    { refreshInterval: 5 * 60_000 }
  );

  return (
    <>
      <Head>
        <title>CRCR Metrics | PyTorch HUD</title>
      </Head>
      <Stack spacing={3} sx={{ p: 3, maxWidth: 1400, mx: "auto" }}>
        <Box display="flex" justifyContent="space-between" alignItems="center">
          <Typography variant="h4">CRCR Metrics</Typography>
          <FormControl size="small" sx={{ minWidth: 140 }}>
            <InputLabel>Time Range</InputLabel>
            <Select
              value={days}
              label="Time Range"
              onChange={(e: SelectChangeEvent<number>) =>
                setDays(Number(e.target.value))
              }
            >
              {CRCR_TIME_RANGES.map(({ days: rangeDays, label }) => (
                <MenuItem key={rangeDays} value={rangeDays}>
                  {label}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
        </Box>

        <Typography variant="body2" color="text.secondary">
          Success rate and failure trends for all CRCR-registered downstream
          repos.{" "}
          <NextLink href="/crcr" passHref legacyBehavior>
            <Link underline="hover">Back to CRCR Summary</Link>
          </NextLink>
        </Typography>

        <Tabs
          value={activeTab}
          onChange={(_, v: MetricsTab) => setActiveTab(v)}
          sx={{ borderBottom: 1, borderColor: "divider" }}
        >
          <Tab label="Pull Requests" value="pr" />
          <Tab label="Nightly" value="nightly" />
        </Tabs>

        {activeTab === "pr" && (
          <MetricsCharts
            data={prData}
            days={days}
            error={prError}
            eventSuffix=""
          />
        )}

        {activeTab === "nightly" && (
          <MetricsCharts
            data={nightlyData}
            days={days}
            error={nightlyError}
            eventSuffix="?event=nightly"
          />
        )}
      </Stack>
    </>
  );
}
