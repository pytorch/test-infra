import { LogCapture, logCaptures } from "lib/ciMetrics/data";
import { int, rangeWords } from "lib/ciMetrics/format";
import { MetricsRange } from "lib/ciMetrics/range";
import { columnHeight, Columns, Plot } from "../chart";
import s from "../ciMetrics.module.css";
import { Column, DataTable } from "../DataTable";
import {
  Block,
  cx,
  LegendKey,
  Part,
  rowsFit,
  Section,
  TABLE_CHROME,
} from "../frame";
import { CountChart, Filling, useActivity } from "../MetricChart";
import { bucketParams, Selection, useRangeQuery } from "../useMetricsQuery";

// The chart over the table.
const CHART_HEIGHT = 158;
const CAPTURE_ROW = 46;

const labelOf = (row: LogCapture) =>
  row.captures.length ? row.captures.join(" · ") : "Not classified";

const hrefOf = (row: LogCapture) =>
  row.captures.length
    ? `/failure?failureCaptures=${encodeURIComponent(
        JSON.stringify(row.captures)
      )}`
    : "/failure";

// The example line, unless it only says the capture again.
function exampleOf(row: LogCapture): string | null {
  if (!row.example) return row.captures.length ? null : "no line captured";
  let rest = row.example;
  for (const part of row.captures) rest = rest.split(part).join(" ");
  rest = rest
    .replace(/FAILED CONSISTENTLY:?/g, " ")
    .replace(/[\s:·]+/g, " ")
    .trim();
  return rest.length < 12 ? null : row.example;
}

function CaptureSeries({
  range,
  row,
  plotId,
  filling,
}: {
  range: MetricsRange;
  row: LogCapture;
  plotId: string;
  filling: Filling;
}) {
  const top = Math.max(1e-9, ...row.series) * 1.1;
  const kind = range.n > 40 ? "tight" : "plain";
  return (
    <Plot
      range={range}
      plotId={plotId}
      className={s.plotInline}
      under="days"
      fill="edge"
      isFilling={filling.isFilling}
      slot
      small
      colKind={kind}
      mark={(i) => ({
        chip: row.series[i] ? int(row.series[i]) : "",
        col: columnHeight(row.series[i], top),
      })}
      readout={(i) => ({
        rows: [
          { swatch: s.swBar, label: "Failed jobs", value: int(row.series[i]) },
        ],
        note: filling.note(i),
      })}
    >
      <i className={s.baseLine} />
      <Columns
        values={row.series}
        top={top}
        kind={kind}
        isFilling={filling.isFilling}
      />
    </Plot>
  );
}

function CapturesPart({ sel }: { sel: Selection }) {
  const { shaped, ...status } = useRangeQuery(
    sel,
    "log_captures_count_historical",
    bucketParams(sel.range),
    logCaptures
  );
  const filling = useActivity(shaped?.range ?? sel.range, "failed");
  const columns: Column<LogCapture>[] = shaped
    ? [
        {
          key: "n",
          label: "Count",
          right: true,
          sort: (row) => row.count,
          cellClassName: s.lead,
          cell: (row) => int(row.count),
        },
        {
          key: "cap",
          label: "Captures",
          text: true,
          sort: labelOf,
          cellClassName: cx(s.grow, s.two),
          cell: (row) => {
            const example = exampleOf(row);
            return (
              <>
                <a
                  className={cx(
                    s.link,
                    s.clip,
                    s.name,
                    row.captures.length ? s.mono : s.muted
                  )}
                  href={hrefOf(row)}
                  title={labelOf(row)}
                >
                  {labelOf(row)}
                </a>
                {example !== null && (
                  <span className={cx(s.sub, s.clip)} title={row.example}>
                    {example}
                  </span>
                )}
              </>
            );
          },
        },
        {
          key: "trend",
          label: rangeWords(shaped.range),
          className: s.hideP,
          cellClassName: cx(s.trendCell, s.hideP),
          cell: (row) => (
            <CaptureSeries
              range={shaped.range}
              row={row}
              filling={filling}
              plotId={`capture:${JSON.stringify(row.captures)}`}
            />
          ),
        },
      ]
    : [];
  return (
    <Part cols={12} rows={2}>
      <Block title="Failed Jobs Log Classifications" status={status}>
        {shaped && (
          <>
            <div className={s.blockChart}>
              <CountChart
                id="failed"
                filling={filling}
                range={shaped.range}
                values={shaped.view.series}
                wide
              />
              <div className={s.legend}>
                <LegendKey
                  swatch={s.swBar}
                  label="Failed jobs over time, every classification together"
                />
              </div>
            </div>
            <DataTable
              columns={columns}
              rows={shaped.view.rows}
              rowKey={(row) => JSON.stringify(row.captures)}
              fit={rowsFit(2, TABLE_CHROME + CHART_HEIGHT, CAPTURE_ROW)}
              noun="kinds"
              own={{ column: "n", way: -1 }}
              rowHeight={CAPTURE_ROW}
              empty="No job on main failed in this range."
            />
          </>
        )}
      </Block>
    </Part>
  );
}

export function FailSection({ sel }: { sel: Selection }) {
  return (
    <Section id="fail">
      <CapturesPart sel={sel} />
    </Section>
  );
}
