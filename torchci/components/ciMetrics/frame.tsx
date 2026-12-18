// Layout primitives: Section, Part, Card, Block, Figure, Keys, LegendKey.

import { FigureParts } from "lib/ciMetrics/format";
import { SCOPES, SECTIONS, SectionId } from "lib/ciMetrics/metrics";
import { Level } from "lib/ciMetrics/scale";
import { Stat } from "lib/ciMetrics/stats";
import { CSSProperties, ReactNode } from "react";
import s from "./ciMetrics.module.css";
import { Tipped, useDefine } from "./hover";
import { PartStatus } from "./useMetricsQuery";

export const cx = (...names: (string | false | null | undefined)[]) =>
  names.filter(Boolean).join(" ");

export const vars = (values: Record<string, string | number>) =>
  values as CSSProperties;

/* ── Icons ── */

const icon = (className: string, d: string) =>
  function Icon() {
    return (
      <svg className={className} viewBox="0 0 24 24" aria-hidden>
        <path d={d} />
      </svg>
    );
  };
export const MoreIcon = icon(s.ic, "M7.5 10l4.5 4.5 4.5-4.5");
export const CloseIcon = icon(s.ic, "M7 7l10 10M17 7L7 17");
// A sorted column's arrow: the way its rows run (down: largest first).
export const SortDownIcon = icon(s.srt, "M12 5v13.5M6.5 13l5.5 5.5 5.5-5.5");
export const SortUpIcon = icon(s.srt, "M12 19V5.5M6.5 11L12 5.5l5.5 5.5");

/* ── A section ── */

function InfoMark({ words }: { words: string }) {
  const handlers = useDefine("", words, true);
  return (
    <span
      className={s.info}
      tabIndex={0}
      role="note"
      aria-label={words}
      {...handlers}
    >
      <svg viewBox="0 0 24 24" aria-hidden>
        <circle cx="12" cy="12" r="8.6" />
        <path d="M12 11v5.4M12 7.7v.2" />
      </svg>
    </span>
  );
}

export function Section({
  id,
  children,
}: {
  id: SectionId;
  children: ReactNode;
}) {
  const section = SECTIONS[id];
  const scope = SCOPES[section.scope];
  return (
    <section className={s.sec} aria-labelledby={`ci-metrics-${id}`}>
      <div className={s.secHead}>
        <h2 className={s.secTitle} id={`ci-metrics-${id}`}>
          {section.title}
        </h2>
        <InfoMark words={section.tip} />
        <Tipped
          title=""
          words={scope.tip}
          className={cx(s.scope, section.scope === "orgs" && s.scopeOrgs)}
        >
          {scope.words}
        </Tipped>
      </div>
      <div className={s.blocks}>{children}</div>
    </section>
  );
}

/* ── A part: so many of the section's twelve columns, so many rows ── */

// Two grid tracks per column so half-column widths split nine columns evenly.
const TRACKS = 2;

export function Part({
  cols,
  rows,
  narrower,
  className,
  children,
}: {
  cols: number;
  rows: number;
  // [medium, small] column overrides where default sizing would leave gaps.
  narrower?: [number, number];
  className?: string;
  children: ReactNode;
}) {
  const size = narrower
    ? s.itOwn
    : cols <= 3
    ? s.itS
    : cols <= 8
    ? s.itM
    : undefined;
  return (
    <div
      className={cx(s.it, size, className)}
      style={vars({
        "--w": cols * TRACKS,
        "--rs": Math.round(rows * 2),
        ...(narrower && {
          "--wm": narrower[0] * TRACKS,
          "--ws": narrower[1] * TRACKS,
        }),
      })}
    >
      {children}
    </div>
  );
}

// Table chrome height (px): title (44) + header (32) + footer (44).
export const TABLE_CHROME = 120;

// Initial row count estimate before a table measures its container.
export const rowsFit = (rows: number, chrome: number, rowHeight: number) =>
  Math.max(1, Math.floor((rows * (275 + 12) - 12 - chrome) / rowHeight));

/* ── What a part shows while it loads, and when it could not ── */

function Shimmer({ className }: { className?: string }) {
  return <div className={cx(s.shimmer, className)} aria-hidden />;
}

function Failed({
  error,
  onRetry,
  className,
}: {
  error: Error;
  onRetry: () => void;
  className?: string;
}) {
  return (
    <div className={cx(s.failed, className)} role="alert">
      <span>Could not load this. {error.message}</span>
      <button type="button" className={cx(s.btn, s.retry)} onClick={onRetry}>
        Try again
      </button>
    </div>
  );
}

/* ── A card: a title and its caption, the figure, the chart ── */

function PercentileBadge({ stat }: { stat: Stat }) {
  return (
    <Tipped
      title=""
      words="Set by Percentile, at the top of the page."
      className={s.pct}
    >
      {stat}
    </Tipped>
  );
}

export function Figure({
  parts,
  word,
}: {
  parts: FigureParts | null;
  word?: string;
}) {
  if (parts === null) return <span className={cx(s.fig, s.figNone)}>—</span>;
  return (
    <span className={s.fig}>
      {parts.digits}
      {parts.sign && <span className={s.figSym}>{parts.sign}</span>}
      {parts.unit && (
        <span className={cx(s.figWord, s.figUnit)}>{parts.unit}</span>
      )}
      {word && <span className={s.figWord}> {word}</span>}
    </span>
  );
}

export function Card({
  title,
  tip,
  badge,
  caption,
  context,
  figure,
  level = "",
  status,
  since = false,
  onPointerMove,
  onPointerLeave,
  children,
}: {
  title: string;
  tip: string;
  badge?: Stat;
  caption?: string | null;
  context?: string;
  figure?: ReactNode;
  level?: Level;
  status: PartStatus;
  // Compact freshness card (title and figure on one line).
  since?: boolean;
  onPointerMove?: React.PointerEventHandler<HTMLDivElement>;
  onPointerLeave?: React.PointerEventHandler<HTMLDivElement>;
  children?: ReactNode;
}) {
  const state = status.ready ? "ready" : status.error ? "failed" : "loading";
  return (
    <div
      className={cx(
        s.card,
        since && s.since,
        state === "ready" && level === "over" && s.over,
        state === "ready" && level === "near" && s.near
      )}
      aria-busy={state === "loading"}
      onPointerMove={state === "ready" ? onPointerMove : undefined}
      onPointerLeave={state === "ready" ? onPointerLeave : undefined}
    >
      <div className={s.cardHead}>
        <hgroup className={s.cardLabel}>
          <h3 className={s.cellName}>
            <Tipped title={title} words={tip}>
              {title}
            </Tipped>
            {badge && <PercentileBadge stat={badge} />}
          </h3>
          {state === "ready" && caption && (
            <p className={s.caption}>{caption}</p>
          )}
          {context && <p className={s.caption}>{context}</p>}
        </hgroup>
        {state === "ready" && figure}
        {state === "loading" && <Shimmer className={s.shimmerFig} />}
      </div>
      {state === "ready" && children}
      {state === "loading" && <Shimmer className={s.shimmerPlot} />}
      {state === "failed" && status.error && (
        <Failed error={status.error} onRetry={status.retry} />
      )}
    </div>
  );
}

/* ── A block: a title row, a body, a foot row ── */

export function Block({
  title,
  tip,
  badge,
  head,
  status,
  children,
}: {
  title: string;
  tip?: string;
  badge?: Stat;
  head?: ReactNode;
  status: PartStatus;
  children?: ReactNode;
}) {
  const state = status.ready ? "ready" : status.error ? "failed" : "loading";
  return (
    <div className={s.block} aria-busy={state === "loading"}>
      <div className={s.blockHead}>
        <h3 className={s.blockTitle}>
          {tip ? (
            <Tipped title={title} words={tip}>
              {title}
            </Tipped>
          ) : (
            title
          )}
          {badge && <PercentileBadge stat={badge} />}
        </h3>
        {state === "ready" && head}
      </div>
      {state === "ready" && children}
      {state === "loading" && <Shimmer className={s.shimmerRows} />}
      {state === "failed" && status.error && (
        <Failed
          error={status.error}
          onRetry={status.retry}
          className={s.failedRows}
        />
      )}
    </div>
  );
}

/* ── Keys: a few choices side by side; the one pressed is raised ── */

export function Keys<Value extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: readonly { value: Value; label: string }[];
  value: Value;
  onChange: (_value: Value) => void;
}) {
  return (
    <div className={s.keys} role="group" aria-label={label}>
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          className={cx(s.btn, s.key, option.value === value && s.keyOn)}
          aria-pressed={option.value === value}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

export function LegendKey({
  swatch,
  label,
  value,
  title,
}: {
  swatch: string;
  label: string;
  value?: string;
  title?: string;
}) {
  return (
    <span className={s.lk} title={title}>
      <i className={cx(s.sw, swatch)} aria-hidden />
      {label}
      {value !== undefined && <b className={s.lkValue}>{value}</b>}
    </span>
  );
}
