import { Box, Skeleton } from "@mui/material";
import FigureBand, {
  FigureBandNote,
  FigureCell,
  FigureCellPlaceholder,
  type FigureCellProps,
} from "components/tests/FigureBand";
import { addDays, type Pricer, type Unit } from "lib/api/tests/cost/contracts";
import type { CostTrend, RunnerHours } from "lib/api/tests/cost/types";
import { COST_WINDOW_DAYS } from "lib/api/tests/cost/windows";
import {
  amount,
  pageFacts,
  rangeText,
  type WindowFigure,
} from "lib/tests/cost/drill";
import { hoursLabel, shareLabel } from "lib/tests/cost/query";
import { pricingNotes } from "lib/tests/cost/ratePeriods";
import type { FigureText } from "lib/tests/figures";
import { Fragment, useMemo } from "react";

export interface PageFactsProps {
  // The day trend of the page's repository and workflow scope, any Show
  // (its daily cells hold the year to date and the last 92 days at least);
  // undefined while that scope's loads, or after it fails.
  trend: CostTrend | undefined;
  // The trend is on its way: its figures' places are held. Without it, a
  // missing trend failed and its figures read as dashes.
  loading: boolean;
  unit: Unit;
  pricer: Pricer | null;
  // The 7-day answer: its PR update and merge signals; undefined while it
  // loads, or after it fails.
  runnerHours?: RunnerHours;
  // The 7-day answer is on its way: its signals' places are held.
  signalsLoading?: boolean;
}

const lines = (...xs: (string | null | undefined)[]) =>
  xs.filter(Boolean).join("\n") || undefined;

// Hours on labels without a rate are said once they reach this share.
const UNPRICED_NOTE = 0.005;

// The signals' places while the 7-day answer loads: the API's two, PR update
// and PR merge (SIGNALS in lib/api/tests/cost/parameters.ts), so the band
// has its six columns before the answer as after. A signal added there
// moves the band once, when the answer arrives, until this follows.
const SIGNAL_PLACEHOLDERS = 2;

// About as wide as the note on the defaults, "Last 28 days · signals last 7
// days · A/B picks don't apply" (about 354px at 14px: Helvetica's widths,
// scaled as "Updated 15 mins ago" measured against them; not measured in a
// browser), so the note's place is held at its width while it loads.
const NOTE_WIDTH = "45.5ch";

const daysWord = (n: number) => (n === 1 ? "day" : `${n} days`);

// A duration as the facts say it: "4.0 h", "27 min".
function signalLabel(seconds: number): string {
  return seconds >= 3600
    ? `${(seconds / 3600).toFixed(1)} h`
    : `${Math.round(seconds / 60)} min`;
}

// A label as a figure: its number, and its unit set small beside it, "4.0"
// and "h", as the tests page's band sets a duration.
function figureOf(label: string): FigureText {
  const [value, unit] = label.split(" ");
  return { value, unit, none: false };
}

// The page's headline facts under its row, as a band of figures
// (FigureBand), as the tests page's starter queries are: annualized, per
// day, per commit and the share with an owner over the last 28 whole days
// (pageFacts), then the PR signals of the last 7 days. Each cell
// is a name, a figure and a short caption, and its tooltip says how the
// figure is counted, in at most three lines. The repository and workflow
// scope only: never the trail or A/B, as the note under the band says with
// both windows, where the tests page says when its table was updated.
export default function PageFacts({
  trend,
  loading,
  unit,
  pricer,
  runnerHours,
  signalsLoading = false,
}: PageFactsProps) {
  const facts = useMemo(
    () => (trend === undefined ? null : pageFacts(trend, unit, pricer)),
    [trend, unit, pricer]
  );
  const usd = unit === "usd" && pricer !== null;
  // The facts' places are held while the trend is on its way.
  const waiting = facts === null && loading;
  // In $: the priced days and the rates' notes, as one line.
  const pricing =
    facts !== null && pricer !== null && usd
      ? [
          facts.perDay.priced
            ? `${facts.perDay.priced.days} of ${facts.perDay.priced.of} days priced`
            : null,
          ...pricingNotes(pricer, facts.days),
        ]
          .filter(Boolean)
          .join(" · ")
      : null;
  // Over the priced days only, so said so when some days have no rates.
  const unpriced = (f: WindowFigure | undefined) =>
    usd && f?.unpriced != null && f.unpriced >= UNPRICED_NOTE
      ? `${shareLabel(f.unpriced)} of ${
          f.priced ? "priced days' " : ""
        }hours unpriced ($0)`
      : null;
  // A figure as its cell says it, "≈" first when its rates are inexact; null
  // until it is known, or when it is blank.
  const said = (
    f: WindowFigure | undefined,
    text: (_v: number) => string,
    scale = 1
  ): FigureText | null =>
    f === undefined || f.value === null
      ? null
      : {
          value: `${f.approx ? "≈" : ""}${text(f.value * scale)}`,
          none: false,
        };
  // A caption that says why a figure is blank, "no rates" or "no data",
  // in place of what the figure would be.
  const captioned = (f: WindowFigure | undefined, caption: string) =>
    f !== undefined && f.value === null && f.blank !== "–" ? f.blank : caption;
  // Runner-hours as the figures write them, "41.6K" (hoursLabel); a
  // commit's to a tenth, "1.2" (amount, its unit left to the caption).
  const fineHours = (v: number) => amount("hours", v).replace(/ h$/, "");
  const usdText = (v: number) => amount("usd", v);
  // The caption: what the figure is a figure of, and over what.
  const per = (what: string) => (usd ? what : `runner-hours ${what}`);

  const perDay = facts?.perDay;
  const perCommit = facts?.perCommit;
  const days = facts?.days ?? [];
  const span =
    days.length === 0
      ? null
      : `${rangeText({ from: days[0], to: days[days.length - 1] })}${
          days.length === 1 ? "" : ` (${days.length} days)`
        }`;
  const signals = runnerHours?.time_to_signal ?? [];
  const signalDays = runnerHours ? COST_WINDOW_DAYS[runnerHours.window] : 0;
  const signalEnd = runnerHours?.end.slice(0, 10);
  // "Last 7 days, Nov 13–19", "Last day, Nov 19": the days before its end.
  const signalWindow = signalEnd
    ? `Last ${daysWord(signalDays)}, ${rangeText({
        from: addDays(signalEnd, -signalDays),
        to: addDays(signalEnd, -1),
      })}`
    : null;

  const cells: (FigureCellProps & { key: string })[] = [
    {
      key: "annualized",
      name: "Annualized",
      figure: said(perDay, usd ? usdText : hoursLabel, 365),
      loading: waiting,
      caption: captioned(perDay, per("a year")),
      title:
        perDay?.value == null
          ? undefined
          : lines(
              `Per day × 365; ${
                said(
                  perDay,
                  (v) =>
                    usd ? amount("usd", v) : `${hoursLabel(v)} runner-hours`,
                  365 / 12
                )?.value
              } a month`,
              pricing,
              unpriced(perDay)
            ),
    },
    {
      key: "per_day",
      name: "Per day",
      figure: said(perDay, usd ? usdText : hoursLabel),
      loading: waiting,
      caption: captioned(perDay, per("a day")),
      title:
        span === null
          ? undefined
          : lines(
              `Daily mean of ${span}, weekends included`,
              pricing,
              unpriced(perDay)
            ),
    },
    {
      key: "per_commit",
      name: "Per commit",
      figure: said(perCommit, usd ? usdText : fineHours),
      loading: waiting,
      caption: captioned(perCommit, per("a commit")),
      title:
        perCommit === undefined
          ? undefined
          : lines(
              `${
                usd ? "$" : "Runner-hours"
              } of pushes to main ÷ ${perCommit.pushes.toLocaleString(
                "en-US"
              )} pushes`,
              pricing,
              unpriced(perCommit)
            ),
    },
    {
      key: "owned",
      name: "Attributed to owners",
      figure:
        facts === null || facts.owned === null
          ? null
          : { value: shareLabel(facts.owned), none: false },
      loading: waiting,
      caption: "of runner-hours",
      title:
        "Share of runner-hours in test files with an owner in today's owners list",
    },
    ...signals.map((s) => ({
      key: s.value,
      name: s.label,
      figure:
        s.p50_seconds === null ? null : figureOf(signalLabel(s.p50_seconds)),
      loading: false,
      caption: s.p50_seconds === null ? "no runs" : `median ${s.workflow} run`,
      title: lines(
        signalWindow,
        `Median ${s.workflow} run time on pushes to main, queue included`,
        s.p90_seconds === null
          ? null
          : `p90 ${signalLabel(s.p90_seconds)} · ${s.runs} runs`
      ),
    })),
  ];
  const placeholders =
    runnerHours === undefined && signalsLoading ? SIGNAL_PLACEHOLDERS : 0;

  // The note: the figures' window, the signals', and that A/B moves
  // neither; each part kept whole when it wraps.
  const note = [
    facts?.window ?? null,
    signals.length > 0 && signalWindow !== null
      ? `signals last ${daysWord(signalDays)}`
      : null,
  ].filter((x): x is string => x !== null);
  return (
    <Box>
      <FigureBand label="Page facts" cells={cells.length + placeholders}>
        {cells.map(({ key, ...cell }) => (
          <FigureCell key={key} {...cell} />
        ))}
        {Array.from({ length: placeholders }, (_, index) => (
          <FigureCellPlaceholder key={index} />
        ))}
      </FigureBand>
      <FigureBandNote
        title={
          note.length === 0
            ? undefined
            : "Whole days only; the A/B picks below don't change these"
        }
      >
        {waiting ? (
          <Skeleton variant="text" sx={{ width: NOTE_WIDTH }} />
        ) : (
          note.map((part, i) => (
            <Fragment key={part}>
              {i > 0 && " · "}
              <Box component="span" sx={{ whiteSpace: "nowrap" }}>
                {part}
                {i === note.length - 1 && " · A/B picks don't apply"}
              </Box>
            </Fragment>
          ))
        )}
      </FigureBandNote>
    </Box>
  );
}
