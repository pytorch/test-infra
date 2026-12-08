// The backpressure page's colors, every one by the theme's mode. The
// capacity buckets take the cost page's first two machine hues (elastic CPU
// blue, elastic GPU orange) and its grey for the other machines (fixed);
// the rules take the hub's status hues: sustained red, surge yellow,
// recovery green.
import { alpha, type Theme } from "@mui/material/styles";
import { hueColors, solidHueColor } from "lib/tests/blockColors";
import type { Bucket } from "lib/tests/cost/backpressure/types";
import { otherMachinesColor } from "lib/tests/cost/colors";
import { paintFill } from "lib/tests/cost/stacks";

export function bucketColor(theme: Theme, bucket: Bucket): string {
  if (bucket === "fixed") return otherMachinesColor(theme);
  return paintFill(theme, {
    kind: "machine",
    position: bucket === "elastic_cpu" ? 0 : 1,
  }).color;
}

export interface RuleColors {
  // Marks: a sustained Issue's bar, a surge Issue's diamond.
  sustained: string;
  surge: string;
  surgeEdge: string;
  // Words in the rule's ink, at the contrast small text needs.
  sustainedText: string;
  surgeText: string;
  recovery: string;
}

export function ruleColors(theme: Theme): RuleColors {
  return {
    sustained: solidHueColor(theme, "red"),
    surge: solidHueColor(theme, "yellow"),
    surgeEdge: hueColors(theme, "yellow").text,
    sustainedText: hueColors(theme, "red").text,
    surgeText: hueColors(theme, "yellow").text,
    recovery: hueColors(theme, "green").text,
  };
}

// The band behind provisional days: a neutral grey wash, darker than a
// weekend's, so it is never read as a surge trigger's yellow; the charts
// add a dashed rule along its top.
export function provisionalBandColor(theme: Theme): string {
  return alpha(
    theme.palette.text.primary,
    theme.palette.mode === "dark" ? 0.09 : 0.065
  );
}

// The rule along the top of the provisional days, dashed as the cost
// page's partial outline.
export const provisionalRuleColor = (theme: Theme): string =>
  theme.palette.text.secondary;
