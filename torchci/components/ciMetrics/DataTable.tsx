// Virtualized scrollable table with column sorting and a "N more" pill
// counting rows below the viewport.

import { int } from "lib/ciMetrics/format";
import { nextSort, SortBy, SortColumn, sortRows } from "lib/ciMetrics/sort";
import {
  HTMLAttributes,
  ReactNode,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import s from "./ciMetrics.module.css";
import { cx, MoreIcon, SortDownIcon, SortUpIcon, vars } from "./frame";

// Header row height in px.
const HEAD = 32;

// Extra rows rendered past each viewport edge for scroll and keyboard focus.
const SPARE = 8;

export interface Column<Row> extends SortColumn<Row> {
  label: string;
  right?: boolean;
  className?: string;
  cellClassName?: string;
  cell: (_row: Row) => ReactNode;
}

interface Box {
  top: number;
  height: number;
}

// First visible row, count ending within the viewport (`seen`, +1px slack
// for fractional heights, excluding clipped rows), and viewport capacity.
function rowsInBox(box: Box, rowHeight: number) {
  return {
    first: Math.max(0, Math.floor(box.top / rowHeight)),
    seen: Math.max(
      0,
      Math.floor((box.top + box.height - HEAD + 1) / rowHeight)
    ),
    held: Math.max(1, Math.ceil((box.height - HEAD) / rowHeight)),
  };
}

export function DataTable<Row>({
  columns,
  rows,
  rowKey,
  fit,
  noun,
  own,
  rowHeight,
  rowProps,
  legend,
  note,
  empty,
}: {
  columns: Column<Row>[];
  rows: Row[];
  rowKey: (_row: Row, _index: number) => string;
  // Initial row estimate before the scroll container is measured.
  fit: number;
  noun: string;
  // Default sort column that `rows` arrives ordered by.
  own: SortBy | null;
  rowHeight: number;
  rowProps?: (_row: Row) => HTMLAttributes<HTMLTableRowElement>;
  legend?: ReactNode;
  note?: ReactNode;
  empty: string;
}) {
  const [asked, setAsked] = useState<SortBy | null>(null);
  const [box, setBox] = useState<Box | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const sorted = useMemo(
    () => sortRows(rows, columns, asked),
    [rows, columns, asked]
  );

  // Skip state updates when a scroll does not change visible row indices.
  const read = (el: { scrollTop: number; clientHeight: number }) =>
    setBox((was) => {
      const next = { top: el.scrollTop, height: el.clientHeight };
      if (was === null) return next;
      const a = rowsInBox(was, rowHeight);
      const b = rowsInBox(next, rowHeight);
      return was.height === next.height &&
        a.first === b.first &&
        a.seen === b.seen
        ? was
        : next;
    });
  const readRef = useRef(read);
  readRef.current = read;
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    readRef.current(el);
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => readRef.current(el));
    observer.observe(el);
    return () => observer.disconnect();
  }, []);

  const total = sorted.length;
  const at = box === null ? null : rowsInBox(box, rowHeight);
  const held = at === null ? Math.max(1, fit) : at.held;
  // Clamp if the row count shrinks below the current scroll offset.
  const first = Math.min(at === null ? 0 : at.first, Math.max(0, total - held));
  const from = Math.max(0, first - SPARE);
  const to = Math.min(total, first + held + 1 + SPARE);
  const below = Math.max(0, total - (at === null ? held : at.seen));
  // Scrollable when even at scrollTop 0 the last row is clipped.
  const whole =
    box === null
      ? held
      : rowsInBox({ top: 0, height: box.height }, rowHeight).seen;
  const scrolls = total > whole;
  const marked = asked ?? own;

  // Move focus to the scroller when the "more" pill unmounts at the bottom.
  const onPill = useRef(false);
  useEffect(() => {
    if (below > 0 || !onPill.current) return;
    onPill.current = false;
    scroller.current?.focus();
  }, [below]);

  // Scroll down one viewport, keeping one row in view for context.
  const bringUp = () => {
    const el = scroller.current;
    if (!el) return;
    const still =
      typeof window !== "undefined" &&
      typeof window.matchMedia === "function" &&
      window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    el.scrollBy({
      top: Math.max(rowHeight, el.clientHeight - HEAD - rowHeight),
      behavior: still ? "auto" : "smooth",
    });
  };

  const head = (column: Column<Row>) => {
    if (!column.sort) {
      return (
        <th
          key={column.key}
          scope="col"
          className={cx(column.right && s.r, column.className)}
        >
          {column.label}
        </th>
      );
    }
    const way =
      marked !== null && marked.column === column.key ? marked.way : 0;
    const arrow = way > 0 ? <SortUpIcon /> : way < 0 ? <SortDownIcon /> : null;
    const order = column.text
      ? way > 0
        ? "A to Z"
        : "Z to A"
      : way > 0
      ? "smallest first"
      : "largest first";
    return (
      <th
        key={column.key}
        scope="col"
        className={cx(
          column.right && s.r,
          way !== 0 && s.sorted,
          column.className
        )}
        aria-sort={way > 0 ? "ascending" : way < 0 ? "descending" : "none"}
      >
        <button
          type="button"
          className={cx(s.btn, s.sortBtn)}
          title={
            way ? `Sorted by this column, ${order}` : "Sort by this column"
          }
          onClick={() => {
            setAsked(nextSort(column, asked, own));
            scroller.current?.scrollTo({ top: 0 });
            setBox((was) => (was === null ? was : { ...was, top: 0 }));
          }}
        >
          {/* Arrow left of right-aligned labels so text stays flush right. */}
          {column.right && arrow}
          {column.label}
          {!column.right && arrow}
        </button>
      </th>
    );
  };

  // Spacer rows above and below the rendered slice to preserve scroll height.
  const room = (count: number) =>
    count > 0 && (
      <tr className={s.tpad} aria-hidden>
        <td colSpan={columns.length} style={{ height: count * rowHeight }} />
      </tr>
    );

  return (
    <>
      <div className={s.twrap}>
        <div
          ref={scroller}
          className={s.tscroll}
          style={vars({ "--row": `${rowHeight}px` })}
          onScroll={(event) => read(event.currentTarget)}
          {...(scrolls
            ? {
                tabIndex: 0,
                role: "group",
                "aria-label": `${int(total)} ${noun}`,
              }
            : {})}
        >
          <table className={s.tv} aria-rowcount={total + 1}>
            <thead>
              <tr aria-rowindex={1}>{columns.map(head)}</tr>
            </thead>
            <tbody>
              {room(from)}
              {sorted.slice(from, to).map((row, k) => {
                const i = from + k;
                return (
                  <tr
                    key={rowKey(row, i)}
                    aria-rowindex={i + 2}
                    {...(rowProps ? rowProps(row) : {})}
                  >
                    {columns.map((column) => (
                      <td
                        key={column.key}
                        className={cx(
                          column.right && s.r,
                          column.cellClassName
                        )}
                      >
                        {column.cell(row)}
                      </td>
                    ))}
                  </tr>
                );
              })}
              {room(total - to)}
            </tbody>
          </table>
          {total === 0 && <div className={s.emptyRows}>{empty}</div>}
        </div>
        {/* Sibling focus ring so it paints over the sticky table header. */}
        <span className={s.tring} aria-hidden />
        {below > 0 && (
          <button
            type="button"
            className={cx(s.btn, s.morePill)}
            title="Scroll down"
            aria-label={`${int(below)} more ${noun}: scroll down`}
            onClick={bringUp}
            onFocus={() => {
              onPill.current = true;
            }}
            onBlur={() => {
              onPill.current = false;
            }}
          >
            {int(below)} more
            <MoreIcon />
          </button>
        )}
      </div>
      {note}
      {legend ? (
        <div className={s.more}>
          <span className={s.moreSpace} />
          {legend}
        </div>
      ) : null}
    </>
  );
}
