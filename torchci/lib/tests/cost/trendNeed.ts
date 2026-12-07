import {
  addDays,
  type Day,
  type DayRange,
  DEFAULT_SHOW,
  type TrendContext,
  type TrendsQuery,
} from "lib/api/tests/cost/contracts";
import type { CostTrend } from "lib/api/tests/cost/types";
import {
  resolveCompare,
  shownRange,
  trendContext,
} from "lib/tests/cost/select";

// What resolveCompare reads before an answer: no day known, and L at its
// earliest (end − 2, yesterday still filling), so a/b read as written (a
// lone side with its neighbour) and a preset, or the rollup's default, at
// its farthest reach.
const reach = (end: Day): TrendContext => ({
  end,
  firstDay: null,
  lastFull: addDays(end, -2),
  days: new Set(),
  filling: new Set(),
});

// The days the page reads the trend's hours on, which its one /trend request
// holds (contracts.ts trendNeedDays sizes periods= from them, the facts'
// days included): the shown window, and A and B as the URL asks for them,
// read before any answer is in, so the first URL already holds them. Once an
// answer for today is in (kept or current), A and B as it resolves them too:
// they sit inside the URL's unless days without data move them (the last two
// bars with data), so an answer for the same A and B asks for the URL that
// brought it, and nothing loads twice. An answer from before 00:00 UTC adds
// nothing: it resolves A and B a day early, and the URL it would size (one
// day longer) would bring an answer for today that sizes it back, over and
// over; trendNeedDays' week to spare already holds what it read.
export function trendNeedRanges(
  q: TrendsQuery,
  today: Day,
  answer: CostTrend | undefined
): DayRange[] {
  const need = [shownRange(q.rollup, q.show ?? DEFAULT_SHOW[q.rollup], today)];
  const sides = (ctx: TrendContext) => {
    const c = resolveCompare(q, ctx);
    if (c !== null) need.push(c.a, c.b);
  };
  sides(reach(today));
  if (answer !== undefined && answer.rollup === "day" && answer.end === today) {
    sides(trendContext(answer));
  }
  return need;
}
