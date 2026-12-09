import HubSelect, {
  HUB_SELECT_DISPLAY_MAX_WIDTH,
  HubSelectSkeleton,
} from "components/tests/HubSelect";
import type { WorkflowPreset } from "lib/api/tests/cost/types";
import { isScope } from "lib/tests/cost/runnerHours";

// The select's values: every workflow, a preset by its API value, and a set
// of the URL's own that is no preset. A preset's is prefixed, so no preset's
// value can be taken for either of the other two.
const ALL = "all";
const CUSTOM = "custom";
const presetValue = (preset: WorkflowPreset) => `preset:${preset.value}`;

// The control's width, in pixels, on the page's default, "Workflows All":
// what its placeholder is cut to, so the row does not move when the presets
// arrive. Estimated from HubSelect's padding, gap and chevron (50px) and the
// two words at 14px, not measured in a browser.
const PLACEHOLDER_WIDTH = 132;

export interface WorkflowsSelectProps {
  // The presets of the 7-day answer (GET /api/tests/cost); undefined until
  // it answers, when the control holds its place, and null once it fails,
  // when there are none and no workflows card to tick others in.
  presets: readonly WorkflowPreset[] | null | undefined;
  // The URL's workflows; none is every workflow.
  scope: readonly string[];
  // A scope that is no preset, in words: "pull + trunk + 2 more" (joinNames).
  customLabel: string;
  onScopeChange: (_workflows: string[]) => void;
}

// The cost page's workflow scope, in the hub's row (HubTabs) as a named
// control (HubSelect), "Workflows All": every workflow or one of the API's
// presets, PR Critical Path with its workflows under its name, in one menu.
// A set the workflows card ticks is no preset: the control says it, a long
// one cut with an ellipsis, and the menu lists it last, chosen, as Custom
// with every one of its workflows under it, where choosing it keeps it.
// Every other choice writes the URL's workflows as the card's keys do, each
// a new history entry (the page's writer).
export default function WorkflowsSelect({
  presets,
  scope,
  customLabel,
  onScopeChange,
}: WorkflowsSelectProps) {
  if (presets === undefined) {
    return <HubSelectSkeleton width={PLACEHOLDER_WIDTH} />;
  }
  const known = presets ?? [];
  const preset =
    scope.length === 0
      ? undefined
      : known.find((each) => isScope(scope, each.workflows));
  const value =
    scope.length === 0
      ? ALL
      : preset === undefined
      ? CUSTOM
      : presetValue(preset);
  const options = [
    { value: ALL, label: "All" },
    ...known.map((each) => ({
      value: presetValue(each),
      label: each.label,
      detail: each.workflows.join(" + "),
    })),
    ...(value === CUSTOM
      ? [{ value: CUSTOM, label: "Custom", detail: scope.join(" + ") }]
      : []),
  ];
  return (
    <HubSelect
      label="Workflows"
      display={
        value === ALL
          ? "All"
          : preset === undefined
          ? customLabel
          : preset.label
      }
      displayMaxWidth={HUB_SELECT_DISPLAY_MAX_WIDTH}
      hint={presets === null ? undefined : "Tick others in the Workflows card"}
      options={options}
      value={value}
      onChange={(next) => {
        if (next === ALL) {
          onScopeChange([]);
          return;
        }
        const chosen = known.find((each) => presetValue(each) === next);
        if (chosen !== undefined) onScopeChange([...chosen.workflows]);
      }}
    />
  );
}
