import { alpha, type Theme } from "@mui/material/styles";
import type { CapacityBucket } from "lib/tests/cost/capacity";

// The Growth tab's colors, every one by the theme's mode. The three buckets
// take Okabe-Ito hues, apart under color-vision deficiency, in a light and
// a dark step: elastic CPU blue, elastic GPU orange, fixed grey (it opens
// no alerts). Red is kept for the days a bucket exceeds projected growth. The
// chart's greys are the theme's text color, faded, so they sit on either
// background; the baseline band takes the Trends chart's grey for its A
// band (TrendBars' sideColor).
const BUCKET_HUES: Record<"light" | "dark", Record<CapacityBucket, string>> = {
  light: { elastic_cpu: "#0072B2", elastic_gpu: "#D55E00", fixed: "#7A7A7A" },
  dark: { elastic_cpu: "#56B4E9", elastic_gpu: "#E69F00", fixed: "#B0B0B0" },
};
const OPEN_RED = { light: "#C62828", dark: "#EF5350" };

export function bucketColor(theme: Theme, bucket: CapacityBucket): string {
  return BUCKET_HUES[theme.palette.mode][bucket];
}

export function openColor(theme: Theme): string {
  return OPEN_RED[theme.palette.mode];
}

export interface ChartInk {
  text: string;
  text2: string;
  text3: string;
  grid: string;
  axis: string;
  // The days before the owner's data, hatched.
  hatch: string;
  // A day of the strip that would not have opened.
  cell: string;
  cross: string;
  // The page's background, for the rings that lift a marker off a line.
  surface: string;
}

export function chartInk(theme: Theme): ChartInk {
  const dark = theme.palette.mode === "dark";
  const ink = theme.palette.text.primary;
  return {
    text: ink,
    text2: theme.palette.text.secondary,
    text3: alpha(ink, dark ? 0.55 : 0.45),
    grid: alpha(ink, dark ? 0.08 : 0.07),
    axis: alpha(ink, dark ? 0.3 : 0.32),
    hatch: alpha(ink, dark ? 0.1 : 0.085),
    cell: alpha(ink, dark ? 0.1 : 0.075),
    cross: alpha(ink, dark ? 0.55 : 0.5),
    surface: theme.palette.background.default,
  };
}
