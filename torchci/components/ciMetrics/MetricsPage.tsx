// /metrics page: four CI health sections driven by URL-backed choices.

import { useTheme } from "@mui/material";
import { DateTimePicker, LocalizationProvider } from "@mui/x-date-pickers";
import { AdapterDayjs } from "@mui/x-date-pickers/AdapterDayjs";
import HubSelect, { HubSelectOption } from "components/tests/HubSelect";
import dayjs from "dayjs";
import { clockText, counted, dayText, zoneText } from "lib/ciMetrics/format";
import {
  bucketSeconds,
  CUSTOM_TIME_RANGE,
  DAY,
  HOUR,
  MetricsRange,
  moveSpanEnd,
  parseRollup,
  rangeBetween,
  rangeOfLastDays,
  rangeOfYearToDate,
  rollupSteps,
  Span,
  spanText,
  YEAR_TO_DATE,
  yearStart,
} from "lib/ciMetrics/range";
import { Stat, STATS } from "lib/ciMetrics/stats";
import { RANGE_DAYS, sameSpan } from "lib/ciMetrics/url";
import { memo, useEffect, useMemo, useRef, useState } from "react";
import s from "./ciMetrics.module.css";
import { cx, vars } from "./frame";
import { HoverProvider, HoverStore, Readout } from "./hover";
import { FailSection } from "./parts/fail";
import { QueueSection } from "./parts/queue";
import { SignalSection } from "./parts/signal";
import { TrunkSection } from "./parts/trunk";
import { forgetLastAnswer, Selection, useLastAnswer } from "./useMetricsQuery";
import { usePageChoice } from "./usePageChoice";

const RANGE_WORDS: Record<(typeof RANGE_DAYS)[number], string> = {
  1: "Last 1 Day",
  3: "Last 3 Days",
  7: "Last 7 Days",
  14: "Last 14 Days",
  30: "Last Month",
  90: "Last Quarter",
  365: "Last Year",
};
const RANGE_OPTIONS: HubSelectOption<string>[] = [
  ...RANGE_DAYS.map((days) => ({
    value: String(days),
    label: RANGE_WORDS[days],
  })),
  { value: String(YEAR_TO_DATE), label: "Year to Date" },
  { value: String(CUSTOM_TIME_RANGE), label: "Custom" },
];

const STAT_OPTIONS: HubSelectOption<Stat>[] = STATS.map((stat) => ({
  value: stat,
  label: stat,
}));

function RollupSelect({
  range,
  onChange,
}: {
  range: MetricsRange;
  onChange: (_step: number | undefined) => void;
}) {
  const automatic = bucketSeconds(range.days);
  const options = rollupSteps(range).map((step) => {
    const duration =
      step < DAY ? counted(step / HOUR, "hours") : counted(step / DAY, "days");
    return {
      value: spanText(step),
      label: step === automatic ? `${duration} · Auto` : duration,
    };
  });
  return (
    <HubSelect
      label="Rollup"
      display={spanText(range.step)}
      options={options}
      value={spanText(range.step)}
      onChange={(value) => {
        const step = parseRollup(value);
        onChange(step === automatic ? undefined : step);
      }}
    />
  );
}

// Debounce custom picker edits so typing a date does not refetch each part.
const CUSTOM_SETTLE_MS = 600;

interface CustomDraft {
  custom: Span;
  // Present if the user chose a rollup after editing the dates, including
  // an explicit return to Auto (undefined).
  rollup?: number;
}

function customRange(span: Span, now: number, rollup?: number) {
  // No further than the hour in progress, which a stop in it runs through.
  const stop = Math.min(span.stop, now + HOUR);
  return rangeBetween(Math.min(span.start, stop - HOUR), stop, now, rollup);
}

// Current epoch hour; null until client mount so SSR and initial render
// match. Advances the page's range on the hour.
function useHour(): number | null {
  const [hour, setHour] = useState<number | null>(null);
  useEffect(() => {
    const tick = () => setHour(Math.floor(Date.now() / 1000 / HOUR));
    tick();
    const id = setInterval(tick, 20 * 1000);
    return () => clearInterval(id);
  }, []);
  return hour;
}

function Updated({ range }: { range: MetricsRange }) {
  const answered = useLastAnswer();
  const stop = range.stop;
  const sameDay =
    answered !== null &&
    new Date(answered).toDateString() === new Date(stop * 1000).toDateString();
  // A range whose last bucket is in progress runs to the present.
  const live = range.open > 0;
  const end = live
    ? "now"
    : sameDay
    ? clockText(stop)
    : `${dayText(stop)}, ${clockText(stop)}`;
  return (
    <span
      className={s.hubUpdated}
      title={
        live
          ? "Current readings were taken at the update time, and every series runs up to it. The last bucket is still in progress."
          : "The readings of now were taken at the first time; every series ends at the second."
      }
    >
      {answered === null
        ? `Loading · series to ${end}`
        : `Updated ${clockText(answered / 1000)} ${zoneText(
            answered / 1000
          )} · series to ${end}`}
    </span>
  );
}

// Memoized so header updates do not re-render sections.
const Sections = memo(function Sections({ sel }: { sel: Selection }) {
  return (
    <>
      <TrunkSection sel={sel} />
      <QueueSection sel={sel} />
      <SignalSection sel={sel} />
      <FailSection sel={sel} />
    </>
  );
});

export default function MetricsPage() {
  const { palette, typography } = useTheme();
  const hour = useHour();
  const { ready, choice, choose } = usePageChoice();
  const { days, stat, rollup } = choice;
  // Stabilize custom span identity across renders with the same endpoints.
  const customStart = choice.custom?.start ?? null;
  const customStop = choice.custom?.stop ?? null;
  const custom = useMemo<Span | null>(
    () =>
      customStart === null || customStop === null
        ? null
        : { start: customStart, stop: customStop },
    [customStart, customStop]
  );
  // Pending picker span before settle, and URL writes still in flight.
  const [draft, setDraft] = useState<CustomDraft | null>(null);
  const sent = useRef<CustomDraft[]>([]);
  useEffect(() => {
    if (draft === null) return;
    const save = () => {
      const write = choose({ days: CUSTOM_TIME_RANGE, ...draft });
      if (write === null) return;
      sent.current.push(draft);
      write.then((landed) => {
        if (landed) return;
        // Revert draft if the write failed or was dropped with no newer edit.
        sent.current = sent.current.filter((item) => item !== draft);
        setDraft((current) => (current === draft ? null : current));
      });
    };
    // A rollup click commits the dates and override in a single URL write.
    if ("rollup" in draft) return save();
    const id = setTimeout(save, CUSTOM_SETTLE_MS);
    return () => clearTimeout(id);
  }, [draft, choose]);
  // When the URL's custom range changes: trim `sent` if it was our own write
  // (keeping any newer draft), otherwise clear `draft` for external navigation.
  useEffect(() => {
    const landed = sent.current
      .map((item) => sameSpan(item.custom, custom))
      .lastIndexOf(true);
    if (landed !== -1) {
      sent.current.splice(0, landed + 1);
    } else {
      sent.current = [];
      setDraft(null);
    }
  }, [custom]);
  useEffect(() => forgetLastAnswer, []);

  const range = useMemo(() => {
    if (hour === null || !ready) return null;
    const now = hour * HOUR;
    if (days === YEAR_TO_DATE) return rangeOfYearToDate(now, rollup);
    if (custom === null) return rangeOfLastDays(days, now, rollup);
    return customRange(custom, now, rollup);
  }, [hour, ready, days, custom, rollup]);

  // Include yearStart so a YTD rollover into a new year counts as a new choice.
  const choiceKey =
    custom !== null
      ? `custom:${custom.start}:${custom.stop}`
      : days === YEAR_TO_DATE && hour !== null
      ? `ytd:${yearStart(hour * HOUR)}`
      : `last:${days}`;
  const sel = useMemo<Selection | null>(
    () =>
      range === null || hour === null
        ? null
        : {
            range,
            stat,
            choice: `${choiceKey}:${range.step}`,
            now: hour * HOUR,
          },
    [range, stat, choiceKey, hour]
  );

  const root = useRef<HTMLDivElement>(null);
  const store = useMemo(() => new HoverStore(), []);
  // A plot caches its readout while the pointer stays in the same bucket.
  useEffect(() => store.clear(), [store, stat, choiceKey, range?.step]);

  const chooseDays = (value: string) => {
    const next = Number(value);
    setDraft(null);
    if (next !== CUSTOM_TIME_RANGE) {
      choose({ days: next, custom: null });
    } else if (range !== null) {
      // The page's range may end with an hour in progress: by hand it stops
      // at the present, which the pickers do not go past.
      const present = Math.floor(Date.now() / 1000);
      choose({
        days: next,
        custom: { start: range.start, stop: Math.min(range.stop, present) },
      });
    }
  };
  const held = draft?.custom ?? custom;
  // Offer intervals for the dates in the pickers while queries still use
  // the committed range.
  const pending = draft && !sameSpan(draft.custom, custom) ? draft : null;
  const chooseRollup = (rollup: number | undefined) => {
    if (pending) setDraft({ ...pending, rollup });
    else choose({ rollup });
  };
  const moveEnd = (end: "start" | "stop", value: dayjs.Dayjs | null) => {
    if (value === null || !value.isValid()) return;
    const seconds = value.unix();
    setDraft((current) => {
      const from = current?.custom ?? custom;
      return from === null
        ? current
        : { custom: moveSpanEnd(from, end, seconds, Date.now() / 1000) };
    });
  };

  return (
    <div
      ref={root}
      className={cx(s.hud, palette.mode === "dark" && s.dark)}
      style={vars({ "--text-font": typography.fontFamily ?? "sans-serif" })}
    >
      <HoverProvider store={store} root={root}>
        <div className={s.page}>
          <div className={s.hubRow}>
            <div>
              <h1 className={s.hubTitle}>CI Metrics</h1>
              <p className={s.hubHint}>
                Hover or tap a number to compare it with the full range.
              </p>
            </div>
            <div
              className={s.hubChoices}
              role="group"
              aria-label="Page choices"
            >
              {range !== null && <Updated range={range} />}
              {range !== null &&
                days === CUSTOM_TIME_RANGE &&
                held !== null && (
                  <LocalizationProvider dateAdapter={AdapterDayjs}>
                    <div className={s.hubInputs}>
                      <DateTimePicker
                        label="Start Time"
                        value={dayjs.unix(held.start)}
                        disableFuture
                        onChange={(value) => moveEnd("start", value)}
                        slotProps={{ textField: { size: "small" } }}
                      />
                      <DateTimePicker
                        label="Stop Time"
                        value={dayjs.unix(held.stop)}
                        disableFuture
                        onChange={(value) => moveEnd("stop", value)}
                        slotProps={{ textField: { size: "small" } }}
                      />
                    </div>
                  </LocalizationProvider>
                )}
              {range !== null && (
                <div className={s.hubInputs}>
                  <div
                    className={s.rangeControls}
                    role="group"
                    aria-label="Time range and rollup"
                  >
                    <HubSelect
                      label="Time Range"
                      display={
                        RANGE_OPTIONS.find(
                          (option) => option.value === String(days)
                        )?.label ?? ""
                      }
                      options={RANGE_OPTIONS}
                      value={String(days)}
                      onChange={chooseDays}
                    />
                    <RollupSelect
                      range={
                        pending && hour !== null
                          ? customRange(
                              pending.custom,
                              hour * HOUR,
                              pending.rollup
                            )
                          : range
                      }
                      onChange={chooseRollup}
                    />
                  </div>
                  <HubSelect
                    label="Percentile"
                    display={stat}
                    options={STAT_OPTIONS}
                    value={stat}
                    onChange={(next) => choose({ stat: next })}
                    hint="Applies to charts with a percentile badge and to viable/strict lag history"
                  />
                </div>
              )}
            </div>
          </div>
          {sel !== null && <Sections sel={sel} />}
        </div>
        {/* In a browser only: it places itself by what it measures. */}
        {hour !== null && <Readout />}
      </HoverProvider>
    </div>
  );
}
