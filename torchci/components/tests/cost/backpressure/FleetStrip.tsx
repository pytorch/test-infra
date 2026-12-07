import { Box, Tooltip, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import { drillColors } from "components/tests/cost/drill/ButterflyRow";
import type { Day } from "lib/api/tests/cost/contracts";
import {
  bucketColor,
  provisionalBandColor,
  ruleColors,
} from "lib/tests/cost/backpressure/colors";
import { dow } from "lib/tests/cost/backpressure/engine";
import {
  dayLabel,
  perCommit,
  seriesName,
} from "lib/tests/cost/backpressure/format";
import type {
  FlatEvent,
  RunResult,
  SeriesResult,
  SimEvent,
} from "lib/tests/cost/backpressure/types";
import type { Rule } from "lib/tests/cost/backpressure/urlState";
import {
  type HistoryRow,
  type Span,
  sustainedSpans,
} from "lib/tests/cost/backpressure/view";
import { weekendBandColor } from "lib/tests/gridColors";
import { useIsomorphicLayoutEffect } from "lib/tests/useIsomorphicLayoutEffect";
import {
  type KeyboardEvent,
  type ReactNode,
  useId,
  useRef,
  useState,
} from "react";

const LABEL_W = 260;
const ROW_H = 22;
const AXIS_H = 20;
const FOOT_H = 24;
const RIGHT = 8;

export interface FleetStripProps {
  R: RunResult;
  rule: Rule;
  rows: readonly HistoryRow[];
  selectedKey: string | null;
  onSelect: (_key: string) => void;
  provisionalFrom: Day;
  whatIf: (_e: FlatEvent) => boolean;
  // The eligible series' open sustained Issues per day, or new surge ones.
  perDay: readonly number[];
  // The long tail is hidden: perDay counts the series shown only.
  tailHidden?: boolean;
}

// The fleet's Issues over the evaluated days, one row per series: a
// sustained Issue a bar from the day it opens to the day it closes, a surge
// Issue ◆ on the day it opens and ◇ on later breaches that add none. An
// owner under the cutoff is drawn hollow and never counted; a what-if's
// marks are striped. Weekends, provisional days and synthetic days are
// shaded behind; the foot counts the eligible Issues per day. A row is a
// button that shows its series.
export default function FleetStrip({
  R,
  rule,
  rows,
  selectedKey,
  onSelect,
  provisionalFrom,
  whatIf,
  perDay,
  tailHidden = false,
}: FleetStripProps) {
  const theme = useTheme();
  const colors = ruleColors(theme);
  const drill = drillColors(theme);
  const id = useId().replace(/:/g, "");
  const boxRef = useRef<HTMLDivElement | null>(null);
  const [width, setWidth] = useState(960);
  useIsomorphicLayoutEffect(() => {
    const el = boxRef.current;
    if (el === null) return;
    const measure = () => {
      if (el.clientWidth > 0) setWidth(el.clientWidth);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const i0 = R.ev0;
  const i1 = R.ev1;
  const nd = Math.max(1, i1 - i0 + 1);
  const labelW = Math.min(LABEL_W, Math.max(150, width * 0.26));
  const cw = Math.max(6, (width - labelW - RIGHT) / nd);
  const plotW = labelW + nd * cw + RIGHT;
  const x = (i: number) => labelW + (i - i0) * cw;
  const top = AXIS_H;
  const bodyH = Math.max(1, rows.length) * ROW_H;
  const H = top + bodyH + FOOT_H;
  const muted = theme.palette.text.secondary;
  const paper = theme.palette.background.paper;
  const everyDay = cw >= 44;

  const columns: ReactNode[] = [];
  const labels: ReactNode[] = [];
  for (let i = i0; i <= i1; i++) {
    const day = R.days[i];
    const w = dow(day);
    const fill =
      i >= R.nR
        ? `url(#${id}-synthetic)`
        : day >= provisionalFrom
        ? provisionalBandColor(theme)
        : w === 0 || w === 6
        ? weekendBandColor(theme)
        : null;
    if (fill)
      columns.push(
        <rect
          key={day}
          x={x(i)}
          y={top}
          width={cw}
          height={bodyH}
          fill={fill}
        />
      );
    if (everyDay || w === 1)
      labels.push(
        <text
          key={day}
          x={x(i) + cw / 2}
          y={13}
          fontSize={11}
          textAnchor="middle"
          fontWeight={w === 1 ? 600 : 400}
          fill={w === 1 ? theme.palette.text.primary : muted}
        >
          {dayLabel(day)}
        </text>
      );
  }

  const tip = (lines: (string | null)[]) => (
    <Box sx={{ whiteSpace: "pre-line", fontVariantNumeric: "tabular-nums" }}>
      {lines.filter((l) => l !== null).join("\n")}
    </Box>
  );
  const tags = (e: FlatEvent | SimEvent, individual: boolean) =>
    [
      whatIf(e as FlatEvent) ? "what-if" : null,
      e.provisional ? "provisional" : null,
      individual ? "would breach individually" : null,
    ]
      .filter(Boolean)
      .join(" · ");
  const asFlat = (rec: SeriesResult, e: SimEvent): FlatEvent => ({
    ...e,
    key: rec.key,
    name: rec.name,
    g: rec.g,
    role: rec.role,
  });

  const spanMark = (
    rec: SeriesResult,
    span: Span,
    y: number,
    individual: boolean
  ) => {
    const open = asFlat(rec, span.open);
    const xa = x(Math.max(i0, span.open.i));
    const xb = span.close ? x(Math.min(i1 + 1, span.close.i)) : x(i1 + 1);
    const w = Math.max(3, xb - xa);
    const hypothetical = whatIf(open);
    const fill = individual
      ? alpha(colors.sustained, 0.22)
      : hypothetical
      ? `url(#${id}-whatif-sustained)`
      : colors.sustained;
    const Q = rec.P;
    const opened = `Opened ${dayLabel(span.open.day)} · ${
      Q.win
    }-day ${perCommit(span.open.v)} > ${perCommit(span.open.T)}${
      Q.k > 1 || Q.n > 1 ? ` · ${span.open.hits} of ${Q.n} checks` : ""
    }`;
    const closed = span.close
      ? span.close.why === "recovered"
        ? `Closed ${dayLabel(span.close.day)} · ${Q.win}-day ${perCommit(
            span.close.v
          )} < ${perCommit(span.close.T)}`
        : `Closed ${dayLabel(span.close.day)} · ${span.close.why}`
      : "Open";
    return (
      <Tooltip
        key={`${span.open.i}`}
        followCursor
        title={tip([
          seriesName(rec),
          opened,
          closed,
          tags(open, individual) || null,
        ])}
      >
        <g>
          <rect
            x={xa}
            y={y - 6}
            width={w}
            height={12}
            rx={3}
            fill={fill}
            stroke={individual || hypothetical ? colors.sustained : "none"}
            strokeDasharray={individual ? "3 2" : undefined}
          />
          {span.close === null && !individual && w > 44 && (
            <text
              x={xb - 4}
              y={y + 3.5}
              fontSize={10}
              fontWeight={600}
              textAnchor="end"
              fill={hypothetical ? colors.sustainedText : "#fff"}
            >
              open →
            </text>
          )}
        </g>
      </Tooltip>
    );
  };

  const diamond = (cx: number, cy: number, s: number) =>
    `M${cx},${cy - s} L${cx + s},${cy} L${cx},${cy + s} L${cx - s},${cy} Z`;
  const surgeMark = (
    rec: SeriesResult,
    e: SimEvent,
    y: number,
    individual: boolean
  ) => {
    const flat = asFlat(rec, e);
    const opens = e.type === "surge";
    const hypothetical = whatIf(flat);
    const cx = x(e.i) + cw / 2;
    const checked = `last ${rec.P.sk} ${rec.P.swd ? "weekdays" : "days"}`;
    const numbers = `${dayLabel(e.day)} · ${checked} ${perCommit(
      e.vW
    )} vs ${perCommit(e.vR)} (+${perCommit(e.rise)} > ${perCommit(e.T)})`;
    const state =
      e.type === "surge"
        ? "◆ Issue opened"
        : e.type === "surge_update"
        ? "◇ surge Issue already open"
        : "◇ sustained Issue open";
    return (
      <Tooltip
        key={`${e.type}${e.i}`}
        followCursor
        title={tip([
          seriesName(rec),
          state,
          numbers,
          tags(flat, individual) || null,
        ])}
      >
        <path
          d={diamond(cx, y, opens ? 6 : 4.5)}
          fill={
            !opens || individual
              ? paper
              : hypothetical
              ? `url(#${id}-whatif-surge)`
              : colors.surge
          }
          stroke={colors.surgeEdge}
          strokeWidth={1.4}
          strokeDasharray={individual ? "2 1.5" : undefined}
          opacity={individual ? 0.75 : 1}
        />
      </Tooltip>
    );
  };

  const keyDown = (key: string) => (event: KeyboardEvent<SVGGElement>) => {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      onSelect(key);
    }
  };
  const nameChars = Math.max(12, Math.floor((labelW - 28) / 6.6));

  return (
    <Box
      ref={boxRef}
      sx={{
        width: "100%",
        overflowX: "auto",
        "& .bp-row:hover .bp-bg": { fill: drill.hover },
        "& .bp-row:focus-visible": { outline: "none" },
        "& .bp-row:focus-visible .bp-bg": {
          stroke: theme.palette.primary.main,
          strokeWidth: 2,
        },
      }}
    >
      <svg
        width={plotW}
        height={H}
        role="group"
        aria-label={`${
          rule === "sustained" ? "Sustained" : "Surge"
        } Issues by series`}
        style={{ display: "block", userSelect: "none" }}
      >
        <defs>
          <pattern
            id={`${id}-synthetic`}
            patternUnits="userSpaceOnUse"
            width={4}
            height={4}
            patternTransform="rotate(135)"
          >
            <rect width={4} height={4} fill={paper} />
            <rect width={1.5} height={4} fill={alpha(muted, 0.35)} />
          </pattern>
          <pattern
            id={`${id}-whatif-sustained`}
            patternUnits="userSpaceOnUse"
            width={4}
            height={4}
            patternTransform="rotate(135)"
          >
            <rect width={4} height={4} fill={alpha(colors.sustained, 0.3)} />
            <rect width={2} height={4} fill={colors.sustained} />
          </pattern>
          <pattern
            id={`${id}-whatif-surge`}
            patternUnits="userSpaceOnUse"
            width={4}
            height={4}
            patternTransform="rotate(135)"
          >
            <rect width={4} height={4} fill={alpha(colors.surge, 0.3)} />
            <rect width={2} height={4} fill={colors.surge} />
          </pattern>
        </defs>
        <g aria-hidden>
          {labels}
          {columns}
        </g>
        {rows.map((row, r) => {
          const { rec, individual } = row;
          const y = top + r * ROW_H + ROW_H / 2;
          const selected = rec.key === selectedKey;
          const name = seriesName(rec);
          const label =
            name.length > nameChars ? `${name.slice(0, nameChars - 1)}…` : name;
          const hue = bucketColor(theme, rec.g.bucket);
          return (
            <g
              key={rec.key}
              className="bp-row"
              role="button"
              tabIndex={0}
              aria-label={`${name}${
                individual ? ", would breach if tracked individually" : ""
              }`}
              aria-pressed={selected}
              onClick={() => onSelect(rec.key)}
              onKeyDown={keyDown(rec.key)}
              style={{ cursor: "pointer" }}
            >
              <rect
                className="bp-bg"
                x={0}
                y={y - ROW_H / 2}
                width={plotW}
                height={ROW_H}
                fill={selected ? drill.selected : "transparent"}
              />
              <line
                x1={labelW}
                x2={plotW - RIGHT}
                y1={y + ROW_H / 2}
                y2={y + ROW_H / 2}
                stroke={theme.palette.divider}
              />
              <rect
                x={4}
                y={y - 5}
                width={10}
                height={10}
                rx={2}
                fill={individual ? "none" : hue}
                stroke={hue}
              />
              <text
                x={20}
                y={y + 4}
                fontSize={12}
                fontWeight={selected ? 600 : 400}
                fill={individual ? muted : theme.palette.text.primary}
                fontStyle={individual ? "italic" : undefined}
              >
                <title>{name}</title>
                {label}
              </text>
              {rule === "sustained"
                ? sustainedSpans(rec).map((span) =>
                    spanMark(rec, span, y, individual)
                  )
                : rec.events
                    .filter(
                      (e) =>
                        e.type === "surge" ||
                        e.type === "surge_update" ||
                        e.type === "surge_covered"
                    )
                    .map((e) => surgeMark(rec, e, y, individual))}
            </g>
          );
        })}
        {rows.length === 0 && (
          <text x={labelW} y={top + 15} fontSize={12} fill={muted}>
            No {rule} Issues with these settings.
          </text>
        )}
        <g aria-hidden>
          <text
            x={labelW - 8}
            y={top + bodyH + 16}
            fontSize={11}
            textAnchor="end"
            fill={muted}
          >
            {rule === "sustained"
              ? "open sustained Issues"
              : "new surge Issues"}
            {tailHidden ? " · tail hidden" : ""}
          </text>
          {perDay.slice(i0, i1 + 1).map((n, k) =>
            n > 0 ? (
              <text
                key={k}
                x={x(i0 + k) + cw / 2}
                y={top + bodyH + 16}
                fontSize={11}
                textAnchor="middle"
                fill={theme.palette.text.primary}
                style={{ fontVariantNumeric: "tabular-nums" }}
              >
                {n}
              </text>
            ) : null
          )}
        </g>
      </svg>
    </Box>
  );
}
