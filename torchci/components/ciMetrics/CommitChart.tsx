import { Fate, FATES } from "lib/ciMetrics/data";
import { counted, int, valueText } from "lib/ciMetrics/format";
import { sharePaths } from "lib/ciMetrics/paths";
import { MetricsRange } from "lib/ciMetrics/range";
import { axisFromZero, Plot, Stack, svgBox, XY } from "./chart";
import s from "./ciMetrics.module.css";
import { cx, Keys } from "./frame";
import { STILL_FILLING, Unit } from "./MetricChart";
import { MetricFigure } from "./MetricFigure";

const PARTS = {
  green: {
    label: "Green",
    definition: "No job failed.",
    swatch: s.green,
    color: "var(--ok)",
  },
  flaky: {
    label: "Flaky",
    definition: "A job failed only on an earlier attempt.",
    swatch: s.flaky,
    color: "var(--warn)",
  },
  red: {
    label: "Red",
    definition: "A job failed on its latest attempt.",
    swatch: s.red,
    color: "var(--bad)",
  },
  none: {
    label: "No CI",
    definition:
      "An earlier commit in a push, or a commit with 10 or fewer jobs and none in flight.",
    swatch: s.swBar,
    color: "var(--data)",
  },
  pending: {
    label: "Pending",
    definition: "A job is still in flight.",
    swatch: s.pending,
    color: "var(--pending)",
  },
};

export function CommitChart({
  range,
  series,
  withCi,
  pendingWithFailures,
  unit,
  onUnit,
}: {
  range: MetricsRange;
  series: Record<Fate, number[]>;
  // Each bucket's commits but the no-CI ones.
  withCi: number[];
  pendingWithFailures: number[];
  unit: Unit;
  onUnit: (_unit: Unit) => void;
}) {
  const { n } = range;
  const isPending = (i: number) => series.pending[i] > 0;
  // Legend and readout follow the stack from the top down. Draw from the
  // bottom up. Both views include pending and no-CI commits in the total.
  const parts = FATES.map((key) => ({
    key,
    ...PARTS[key],
    series: series[key],
  }));
  const stack = [...parts].reverse();
  const totals = Array.from({ length: n }, (_, i) =>
    parts.reduce((sum, part) => sum + part.series[i], 0)
  );
  const top = unit === "pct" ? 100 : Math.max(1, ...totals) * 1.08;
  const bands =
    unit === "pct"
      ? sharePaths(
          stack.map((part) => part.series),
          totals
        )
      : null;

  // In %, a share is its band's height, out of every commit. In Count, it is
  // out of the commits with CI, as the rates above the chart are, and does
  // not apply to the no-CI ones.
  function shareOf(key: Fate, i: number) {
    if (unit !== "pct" && key === "none") {
      return <span className={s.tipAside}>N/A</span>;
    }
    const of = unit === "pct" ? totals[i] : withCi[i];
    return valueText(of ? (100 * series[key][i]) / of : null, "pct");
  }

  function note(i: number) {
    if (!isPending(i)) return;
    const failed = pendingWithFailures[i];
    return failed
      ? `${counted(failed, "pending commits")} had at least one failed attempt.`
      : STILL_FILLING;
  }

  return (
    <>
      <XY range={range} lines={axisFromZero(top, unit)}>
        <Plot
          range={range}
          plotId="commits_chart"
          label="Commits on main by bucket. Use the left and right arrows to inspect buckets."
          slot={!bands}
          fill={bands ? "veil" : "edge"}
          isFilling={isPending}
          mark={(i) => ({
            chip: totals[i] ? int(totals[i]) : "",
            dots: bands?.map((band, k) => ({
              y: band.dots[i],
              color: stack[k].color,
            })),
          })}
          readout={(i) => ({
            rows: [],
            table: {
              head: [{ label: "" }, { label: "Commits" }, { label: "Share" }],
              rows: [
                {
                  cells: ["All commits", int(totals[i]), ""],
                  faint: !totals[i],
                },
                ...parts.map((part) => {
                  const count = part.series[i];
                  return {
                    cells: [part.label, int(count), shareOf(part.key, i)],
                    swatch: part.swatch,
                    faint: !count,
                  };
                }),
              ],
            },
            note: note(i),
          })}
        >
          {bands ? (
            <svg className={s.pv} {...svgBox(n)}>
              {bands.map(({ area }, k) => (
                <path
                  key={k}
                  d={area}
                  style={{ fill: stack[k].color, fillOpacity: "var(--area)" }}
                />
              ))}
              {/* Draw edges top-down so the band underneath shows through
                  wherever the band above has zero thickness. */}
              {parts.map((part, k) => (
                <path
                  key={part.label}
                  d={bands[bands.length - k - 1].edge}
                  stroke={part.color}
                  strokeWidth={1.25}
                  strokeLinejoin="round"
                />
              ))}
            </svg>
          ) : (
            <Stack
              parts={stack}
              share={false}
              top={top}
              n={n}
              isFilling={isPending}
            />
          )}
          {!totals.some(Boolean) && (
            <span className={s.hollow}>No commits in this range</span>
          )}
        </Plot>
      </XY>
      <div className={cx(s.legend, s.commitLegend)}>
        {parts.map((part) => (
          <MetricFigure
            key={part.label}
            range={range}
            title={`${part.label} commits`}
            unit="count"
            latest={part.series[n - 1]}
            total={part.series.reduce((sum, count) => sum + count, 0)}
            definition={part.definition}
            className={s.lk}
          >
            <i className={cx(s.sw, part.swatch)} aria-hidden />
            {part.label}
          </MetricFigure>
        ))}
        <div className={s.legendKeys}>
          <Keys
            label="Commits as"
            options={[
              { value: "count", label: "Count" },
              { value: "pct", label: "%" },
            ]}
            value={unit}
            onChange={onUnit}
          />
        </div>
      </div>
    </>
  );
}
