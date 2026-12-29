import type { CostView } from "components/tests/cost/CostTabs";
import HubSelect from "components/tests/HubSelect";
import {
  type Attribution,
  ATTRIBUTIONS,
  DEFAULT_ATTRIBUTION,
} from "lib/api/tests/cost/contracts";
import { DEFAULT_GROWTH_ATTRIBUTION } from "lib/tests/cost/growthUrl";

// Each view's attribution when its URL names none: Overview's is the API's.
export const VIEW_ATTRIBUTION: Record<CostView, Attribution> = {
  overview: DEFAULT_ATTRIBUTION,
  growth: DEFAULT_GROWTH_ATTRIBUTION,
};
const VIEW_NAMES: Record<CostView, string> = {
  overview: "Overview",
  growth: "Growth",
};

export const ATTRIBUTION_LABELS: Record<Attribution, string> = {
  occupancy: "Occupancy",
  test_ratio: "Test ratio",
};
const DETAILS: Record<Attribution, string> = {
  occupancy:
    "Splits each test job's runner time among the test files running at each moment. Files running side by side share that time, a file running alone gets all of it, and setup and idle time follow the same split.",
  test_ratio:
    "Splits each test job's runner time in proportion to each file's test time: the summed durations of its tests, executed and skipped. A file with 30% of the job's test time gets 30% of its runner time however the files overlapped, so shares are steadier day to day.",
};
const HINT = "Both divide the same job hours; only each file's share differs.";

export interface AttributionSelectProps {
  // The view the select is on: its default is listed first.
  view: CostView;
  value: Attribution;
  onChange: (_value: Attribution) => void;
}

// How the cost views split each test job's runner time among its test
// files, in the hub's row (HubTabs) as a named control (HubSelect), "Split
// by Occupancy". The menu says what each split does and which view each is
// the default of, so the two views' defaults never read as a mistake.
export default function AttributionSelect({
  view,
  value,
  onChange,
}: AttributionSelectProps) {
  const own = VIEW_ATTRIBUTION[view];
  const order = [own, ...ATTRIBUTIONS.filter((a) => a !== own)];
  const tag = (a: Attribution) =>
    (Object.keys(VIEW_NAMES) as CostView[])
      .filter((v) => VIEW_ATTRIBUTION[v] === a)
      .map((v) => `default on ${VIEW_NAMES[v]}`)
      .join(" · ") || undefined;
  return (
    <HubSelect
      label="Split by"
      display={ATTRIBUTION_LABELS[value]}
      hint={HINT}
      options={order.map((a) => ({
        value: a,
        label: ATTRIBUTION_LABELS[a],
        detail: DETAILS[a],
        tag: tag(a),
      }))}
      value={value}
      onChange={onChange}
    />
  );
}
