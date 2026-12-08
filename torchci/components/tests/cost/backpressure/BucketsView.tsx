import { Box, ButtonBase, Typography, useTheme } from "@mui/material";
import CostFrame from "components/tests/cost/CostFrame";
import KeyButton from "components/tests/cost/KeyButton";
import FactPill from "components/tests/FactPill";
import LoadError from "components/tests/LoadError";
import {
  bucketFacts,
  bucketTree,
  treeDays,
  type TreeNode,
} from "lib/tests/cost/backpressure/buckets";
import { bucketColor } from "lib/tests/cost/backpressure/colors";
import {
  BUCKET_NAMES,
  pctText,
  perCommit,
  rangeText,
} from "lib/tests/cost/backpressure/format";
import type { Params, Prepared } from "lib/tests/cost/backpressure/types";
import type {
  BpQueryPatch,
  TreeOrder,
  TreeWindow,
} from "lib/tests/cost/backpressure/urlState";
import { MONOSPACE_FONT_FAMILY } from "lib/tests/header";
import { headerKeyFocusRing } from "lib/tests/headerColors";
import { type ReactNode, useMemo, useState } from "react";
import type { MachinesState } from "./BackpressureBody";

export interface BucketsViewProps {
  prep: Prepared;
  params: Pick<Params, "bw0" | "bw1">;
  tree: TreeOrder;
  treeWindow: TreeWindow;
  machines: MachinesState;
  onChange: (_patch: BpQueryPatch) => void;
}

const TREES: readonly { id: TreeOrder; label: string }[] = [
  { id: "machine", label: "Capacity → Machine → Label → Owner" },
  { id: "label", label: "Capacity → Label → Owner" },
];

const SOURCE_NAMES: Record<string, string> = {
  osdc: "OSDC runner",
  osdc_reserved: "OSDC reserved",
  scale_config: "scale config",
  default: "default",
  unmapped: "not in the map",
};

// What each capacity bucket holds: every owner's push:main h/commit over
// the days chosen (the baseline window, or the last 5 or 28 whole days) as
// a tree, bucket → machine → runner label → owner (or bucket → label →
// owner), each row its share of its parent; a label with its bucket's
// source and reason from the capacity map, a machine guessed from label
// names marked. Chips: each bucket's total, the unattributed share of
// elastic GPU and the labels missing from the map. The machine tree waits
// for the machines list.
export default function BucketsView({
  prep,
  params,
  tree,
  treeWindow,
  machines,
  onChange,
}: BucketsViewProps) {
  const theme = useTheme();
  const days = useMemo(
    () => treeDays(prep, params, treeWindow),
    [prep, params, treeWindow]
  );
  const waiting = tree === "machine" && machines.status !== "ready";
  const nodes = useMemo(
    () => (days && !waiting ? bucketTree(prep, days, tree) : null),
    [prep, days, tree, waiting]
  );
  const facts = useMemo(
    () => (days ? bucketFacts(prep, days) : null),
    [prep, days]
  );
  const [open, setOpen] = useState<ReadonlySet<string>>(
    () => new Set(["elastic_cpu", "elastic_gpu", "fixed"])
  );
  const toggle = (id: string) =>
    setOpen((was) => {
      const next = new Set(was);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  const windows: readonly { id: TreeWindow; label: string }[] = [
    {
      id: "baseline",
      label: `Baseline ${rangeText({ from: params.bw0, to: params.bw1 })}`,
    },
    { id: "last5", label: "Last 5 days" },
    { id: "last28", label: "Last 28 days" },
  ];
  const keys = (
    <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.75 }}>
      {windows.map((w) => (
        <KeyButton
          key={w.id}
          title={`Pool over ${w.label.toLowerCase()}`}
          active={treeWindow === w.id}
          onClick={() => onChange({ treeWindow: w.id })}
        >
          {w.label}
        </KeyButton>
      ))}
    </Box>
  );

  const rows: ReactNode[] = [];
  const walk = (list: readonly TreeNode[], depth: number) => {
    for (const n of list) {
      rows.push(
        <NodeRow
          key={n.id}
          node={n}
          depth={depth}
          open={open.has(n.id)}
          onToggle={() => toggle(n.id)}
        />
      );
      if (open.has(n.id)) walk(n.children, depth + 1);
    }
  };
  if (nodes) walk(nodes, 0);

  return (
    <CostFrame
      title="Buckets"
      note={
        days
          ? `push:main h/commit · ${rangeText({
              from: days.from,
              to: days.to,
            })}`
          : undefined
      }
      keys={keys}
      loading={waiting && machines.status === "loading"}
    >
      <Box sx={{ display: "flex", flexDirection: "column", gap: 1.25 }}>
        {facts && (
          <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.75 }}>
            {(["elastic_cpu", "elastic_gpu", "fixed"] as const).map((b) => (
              <FactPill
                key={b}
                mark={
                  <Box
                    component="span"
                    aria-hidden
                    sx={{
                      width: 10,
                      height: 10,
                      borderRadius: "2px",
                      backgroundColor: bucketColor(theme, b),
                    }}
                  />
                }
                label={BUCKET_NAMES[b]}
                title={`${pctText(
                  facts.total > 0 ? facts.perCommit[b] / facts.total : 0
                )} of every bucket's h/commit`}
              >
                {perCommit(facts.perCommit[b])} h/commit
              </FactPill>
            ))}
            <FactPill
              label="Unattributed"
              title="The unattributed owners' share of elastic GPU's h/commit: shown, never alerted"
            >
              {pctText(facts.unattributedGpu)} of elastic GPU
            </FactPill>
            <FactPill
              label="Unmapped labels"
              muted={facts.unmapped.length === 0}
              title={
                facts.unmapped.length
                  ? `Read as fixed: ${facts.unmapped.join(", ")}`
                  : "Every label with hours is in the capacity map"
              }
            >
              {facts.unmapped.length}
            </FactPill>
          </Box>
        )}
        <Box
          role="group"
          aria-label="Tree"
          sx={{ display: "flex", flexWrap: "wrap", gap: 0.75 }}
        >
          {TREES.map((t) => (
            <KeyButton
              key={t.id}
              title={`Group the hours ${t.label}`}
              active={tree === t.id}
              onClick={() => onChange({ tree: t.id })}
            >
              {t.label}
            </KeyButton>
          ))}
        </Box>
        {days === null ? (
          <Typography variant="body2" color="text.secondary">
            No pushes to main on these days.
          </Typography>
        ) : waiting ? (
          machines.status === "error" ? (
            <LoadError
              what="the machines"
              error={machines.error}
              onRetry={machines.retry}
            />
          ) : (
            <Typography variant="body2" color="text.secondary">
              Loading machines… (the label tree doesn&apos;t need them)
            </Typography>
          )
        ) : (
          <Box
            component="table"
            sx={{
              width: "100%",
              borderCollapse: "collapse",
              typography: "body2",
              fontVariantNumeric: "tabular-nums",
              "& th": {
                textAlign: "left",
                fontWeight: 500,
                color: "text.secondary",
                borderBottom: `1px solid ${theme.palette.divider}`,
                px: 1,
                py: 0.5,
                whiteSpace: "nowrap",
              },
              "& td": {
                px: 1,
                py: 0.25,
                borderBottom: `1px solid ${theme.palette.divider}`,
                verticalAlign: "middle",
              },
            }}
          >
            <thead>
              <tr>
                <th>
                  {tree === "machine" ? "Bucket · machine" : "Bucket"} · label ·
                  owner
                </th>
                <Box component="th" sx={{ textAlign: "right !important" }}>
                  h/commit
                </Box>
                <th>Share of parent</th>
                <th>Details</th>
              </tr>
            </thead>
            <tbody>{rows}</tbody>
          </Box>
        )}
        {days && (
          <Typography variant="caption" color="text.secondary">
            Σ push:main runner-hours ÷ {days.pushes.toLocaleString("en-US")}{" "}
            pushes to main, whole days only
            {days.missing > 0
              ? ` (${days.missing} day${
                  days.missing > 1 ? "s" : ""
                } without daily totals left out)`
              : ""}
            . Bucket, source and reason come from the capacity map.
          </Typography>
        )}
      </Box>
    </CostFrame>
  );
}

function NodeRow({
  node,
  depth,
  open,
  onToggle,
}: {
  node: TreeNode;
  depth: number;
  open: boolean;
  onToggle: () => void;
}) {
  const theme = useTheme();
  const color = bucketColor(theme, node.bucket);
  const name =
    node.kind === "label" ? (
      <Box
        component="span"
        sx={{ fontFamily: MONOSPACE_FONT_FAMILY, fontSize: "0.8rem" }}
      >
        {node.name}
      </Box>
    ) : (
      <Box
        component="span"
        sx={{ fontWeight: node.kind === "bucket" ? 600 : 400 }}
      >
        {node.name}
      </Box>
    );
  const details: string[] = [];
  if (node.kind === "bucket")
    details.push(
      `${node.machines} machines · ${node.labels} labels · ${node.owners} owners`
    );
  if (node.kind === "machine") {
    details.push(`${node.labels} labels · ${node.owners} owners`);
    if (node.estimated > 0)
      details.push(
        node.estimated === node.labels
          ? "estimated from label names"
          : `${node.estimated} of ${node.labels} labels estimated`
      );
  }
  if (node.kind === "label" && node.capacity) {
    details.push(
      `${SOURCE_NAMES[node.capacity.source] ?? node.capacity.source}: ${
        node.capacity.reason
      }`
    );
    if (node.estimated > 0) details.push("machine estimated");
  }
  if (node.kind === "owner" && node.unattributed)
    details.push("unattributed · never alerted");
  return (
    <tr>
      <Box component="td" sx={{ pl: `${8 + depth * 18}px !important` }}>
        <Box sx={{ display: "inline-flex", alignItems: "center", gap: 0.5 }}>
          {node.children.length > 0 ? (
            <ButtonBase
              aria-expanded={open}
              aria-label={`${open ? "Fold" : "Open"} ${node.name}`}
              onClick={onToggle}
              sx={{
                width: 18,
                color: "text.secondary",
                "&.Mui-focusVisible": headerKeyFocusRing(theme),
              }}
            >
              {open ? "▾" : "▸"}
            </ButtonBase>
          ) : (
            <Box component="span" sx={{ width: 18 }} />
          )}
          {node.kind === "bucket" && (
            <Box
              component="span"
              aria-hidden
              sx={{
                width: 10,
                height: 10,
                borderRadius: "2px",
                backgroundColor: color,
              }}
            />
          )}
          {name}
        </Box>
      </Box>
      <Box
        component="td"
        sx={{
          textAlign: "right",
          fontWeight: node.kind === "bucket" ? 600 : 400,
        }}
      >
        {perCommit(node.perCommit)}
      </Box>
      <Box component="td" sx={{ whiteSpace: "nowrap", width: 150 }}>
        <Box
          component="span"
          aria-hidden
          sx={{
            display: "inline-block",
            width: `${Math.max(1, Math.round(node.share * 80))}px`,
            height: 6,
            mr: 0.75,
            verticalAlign: "middle",
            borderRadius: "1px",
            backgroundColor: color,
            opacity: node.kind === "bucket" ? 1 : 0.7,
          }}
        />
        <Box component="span" sx={{ color: "text.secondary" }}>
          {pctText(node.share)}
        </Box>
      </Box>
      <Box
        component="td"
        sx={{
          color: "text.secondary",
          typography: "caption",
          fontStyle:
            node.estimated > 0 && node.kind !== "bucket" ? "italic" : "normal",
        }}
      >
        {details.join(" · ")}
      </Box>
    </tr>
  );
}
