import {
  counted,
  figureParts,
  int,
  MetricUnit,
  valueText,
  withStat,
} from "lib/ciMetrics/format";
import { DAY, HOUR, MetricsRange } from "lib/ciMetrics/range";
import { Stat } from "lib/ciMetrics/stats";
import { ReactNode } from "react";
import s from "./ciMetrics.module.css";
import { cx, Figure } from "./frame";
import { useComparison } from "./hover";

type ReadingNote =
  | null // Waiting for the first sample in an unfinished interval.
  | string
  | { hits: number; of: number }
  | { sample: string; minimum: number };

export function sampleNote(
  noun: string,
  count: number,
  hits?: number,
  filling?: string
) {
  if (!count) return filling ? null : `No ${noun}`;
  return hits === undefined ? counted(count, noun) : { hits, of: count };
}

function noteText(note?: ReadingNote) {
  if (!note || typeof note !== "object") return note;
  if ("sample" in note) return `${note.sample} · ${note.minimum} needed`;
  return `${int(note.hits)} of ${int(note.of)}`;
}

function spanText(seconds: number) {
  const days = Math.floor(seconds / DAY);
  const hours = (seconds % DAY) / HOUR;
  return [days && `${days}d`, hours && `${hours}h`].filter(Boolean).join(" ");
}

function intervalLabel(range: MetricsRange) {
  return `${range.open ? "Last" : "Final"} ${spanText(range.step)}`;
}

export const CURRENT_CAPTION = "As of the last update";

export function intervalCaption(
  range: MetricsRange,
  note: ReadingNote = "Total"
) {
  const period = intervalLabel(range);
  if (note === null) return `${period} · Still filling`;
  const when = `in the ${period.toLowerCase()}`;
  if (typeof note === "string") return `${note} ${when}`;
  if ("sample" in note)
    return `${note.sample} ${when} · ${note.minimum} needed`;
  return `${int(note.hits)}/${int(note.of)} ${when}`;
}

export function MetricFigure({
  title,
  range,
  unit,
  latest,
  total,
  now,
  heading,
  word,
  latestNote = word,
  totalNote = word,
  stat,
  className,
  definition,
  children,
}: {
  title: string;
  range: MetricsRange;
  unit: MetricUnit;
  latest: number | null;
  // A snapshot can have activity rather than a second count (disabled tests).
  total: number | string | null;
  now?: boolean;
  heading?: string;
  latestNote?: ReadingNote;
  totalNote?: ReadingNote;
  stat?: Stat;
  word?: string;
  className?: string;
  definition?: string;
  children?: ReactNode;
}) {
  const full = `Full ${spanText(range.stop - range.start)}`;
  const rows = [
    {
      label: now ? "Now" : withStat(intervalLabel(range), stat),
      value: valueText(latest, unit),
      note: noteText(latestNote),
    },
    {
      label: withStat(full, stat),
      value: typeof total === "string" ? total : valueText(total, unit),
      note: noteText(totalNote),
    },
  ];
  const description = [
    title,
    ...rows.map(({ label, value, note }) =>
      [label, value === "—" ? "unavailable" : value, note]
        .filter(Boolean)
        .join(", ")
    ),
    definition,
  ]
    .filter(Boolean)
    .join(". ");
  const handlers = useComparison(
    description,
    <div className={typeof total === "string" ? s.activity : undefined}>
      {rows.map(({ label, value, note }) => (
        <div key={label} className={s.readRow}>
          <span className={cx(s.readValue, value === "—" && s.figNone)}>
            {value}
          </span>
          <span className={s.readSide}>
            <span>{label}</span>
            {note && <span className={s.readNote}>{note}</span>}
          </span>
        </div>
      ))}
      {definition && <div className={s.tipNote}>{definition}</div>}
    </div>
  );
  return (
    <button
      type="button"
      className={cx(s.btn, !children && s.reading, className)}
      aria-label={description}
      {...handlers}
    >
      {children ?? (
        <>
          {heading && <span className={s.readHeading}>{heading}</span>}
          <span className={s.valueLine}>
            <Figure parts={figureParts(latest, unit)} />
            {word && <span className={s.readWord}>{word}</span>}
          </span>
        </>
      )}
    </button>
  );
}
