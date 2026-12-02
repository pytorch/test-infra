import ChevronRightIcon from "@mui/icons-material/ChevronRight";
import ExpandMoreIcon from "@mui/icons-material/ExpandMore";
import {
  Alert,
  alpha,
  Button,
  Link,
  Paper,
  Stack,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableRow,
  Typography,
} from "@mui/material";
import type {
  ReleaseBoard,
  ReleaseMilestoneItems,
  ReleaseReverts,
  ReleaseStep,
} from "lib/api/releases/types";
import {
  releaseErrorMessage,
  type ReleaseResource,
} from "lib/releasePortal/api";
import { isSafeReleaseUrl } from "lib/releasePortal/url";
import { Fragment, useState } from "react";
import {
  ReleaseEvidenceCell,
  ReleaseRcChip,
  ReleaseStatusChip,
  ReleaseTier,
} from "./ReleaseComponents";

type ReleasePhase = ReleaseBoard["phases"][number];

// The steps whose row expands into a table of the items behind their evidence.
const MILESTONE_STEP_IDS = new Set(["1.2", "2.9", "3.1"]);
const REVERT_STEP_IDS = new Set(["2.13"]);

type StepDetails = "milestone" | "reverts";

const STEP_DETAILS_LABELS: Record<
  StepDetails,
  { button: string; aria: string }
> = {
  milestone: {
    button: "Outstanding items",
    aria: "Outstanding milestone items",
  },
  reverts: { button: "Pending reverts", aria: "Pending reverts" },
};

function stepDetails(id: string): StepDetails | null {
  if (MILESTONE_STEP_IDS.has(id)) return "milestone";
  if (REVERT_STEP_IDS.has(id)) return "reverts";
  return null;
}

function label(value: string): string {
  return value.replaceAll("_", " ");
}

function StepGuidance({
  step,
  statuses,
}: {
  step: ReleaseStep;
  statuses: Map<string, ReleaseStep["status"]>;
}) {
  if (step.status === "done") return null;

  const unmet = step.depends_on.filter((id) => statuses.get(id) !== "done");
  const runbook = step.runbook && Object.entries(step.runbook)[0];
  if (step.manual === null && !runbook && unmet.length === 0) {
    return null;
  }

  return (
    <Stack spacing={0.25} sx={{ mt: 0.5 }}>
      {step.manual !== null && (
        <Typography variant="body2" color="text.secondary">
          What to check: {step.manual.what_to_check}{" "}
          {isSafeReleaseUrl(step.manual.link) && (
            <Link href={step.manual.link} rel="noreferrer" target="_blank">
              Open check
            </Link>
          )}
        </Typography>
      )}
      {runbook && (
        <Typography variant="body2" color="text.secondary">
          Runbook:{" "}
          {runbook[0] === "url" ? (
            isSafeReleaseUrl(runbook[1]) ? (
              <Link href={runbook[1]} rel="noreferrer" target="_blank">
                Open runbook
              </Link>
            ) : (
              "Unavailable"
            )
          ) : (
            `${runbook[0]} ${runbook[1]}`
          )}
        </Typography>
      )}
      {unmet.length > 0 && (
        <Typography variant="body2" color="text.secondary">
          Waits for {unmet.join(", ")}
        </Typography>
      )}
    </Stack>
  );
}

function MilestoneItems({
  milestone,
}: {
  milestone: ReleaseResource<ReleaseMilestoneItems>;
}) {
  if (milestone.data === undefined) {
    if (milestone.error !== undefined) {
      return (
        <ResourceUnavailable
          error={milestone.error}
          retry={milestone.retry}
          what="outstanding milestone items"
        />
      );
    }
    return (
      <Typography color="text.secondary" variant="body2">
        Loading outstanding milestone items…
      </Typography>
    );
  }

  if (milestone.data.milestone === null) {
    return (
      <Typography color="text.secondary" variant="body2">
        Outstanding milestone items have not been scanned yet.
      </Typography>
    );
  }

  if (milestone.data.outstanding.length === 0) {
    return (
      <Typography color="text.secondary" variant="body2">
        No outstanding milestone items.
      </Typography>
    );
  }

  return (
    <TableContainer component={Paper} variant="outlined">
      <Table aria-label="Outstanding milestone items" size="small">
        <TableHead>
          <TableRow>
            <TableCell>Item</TableCell>
            <TableCell>Kind</TableCell>
            <TableCell>Title</TableCell>
            <TableCell>State</TableCell>
            <TableCell>Reason</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {milestone.data.outstanding.map((item) => (
            <TableRow key={`${item.kind}-${item.number}`}>
              <TableCell>
                {isSafeReleaseUrl(item.url) ? (
                  <Link href={item.url} rel="noreferrer" target="_blank">
                    #{item.number}
                  </Link>
                ) : (
                  `#${item.number}`
                )}
              </TableCell>
              <TableCell>{label(item.kind)}</TableCell>
              <TableCell sx={{ maxWidth: 480, overflowWrap: "anywhere" }}>
                {item.title}
              </TableCell>
              <TableCell>{label(item.state)}</TableCell>
              <TableCell>{label(item.reason)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </TableContainer>
  );
}

function ResourceUnavailable({
  error,
  retry,
  what,
}: {
  error: unknown;
  retry: () => Promise<unknown>;
  what: string;
}) {
  return (
    <Alert
      severity="error"
      action={
        <Button color="inherit" size="small" onClick={() => void retry()}>
          Retry
        </Button>
      }
    >
      {`Could not load ${what}: ${releaseErrorMessage(error)}`}
    </Alert>
  );
}

function SafeLink({ url, text }: { url: string | null; text: string }) {
  return url !== null && isSafeReleaseUrl(url) ? (
    <Link href={url} rel="noreferrer" target="_blank">
      {text}
    </Link>
  ) : (
    <>{text}</>
  );
}

function PendingReverts({
  reverts,
}: {
  reverts: ReleaseResource<ReleaseReverts>;
}) {
  if (reverts.data === undefined) {
    if (reverts.error !== undefined) {
      return (
        <ResourceUnavailable
          error={reverts.error}
          retry={reverts.retry}
          what="pending reverts"
        />
      );
    }
    return (
      <Typography color="text.secondary" variant="body2">
        Loading pending reverts…
      </Typography>
    );
  }

  if (reverts.data.last_checked === null) {
    return (
      <Typography color="text.secondary" variant="body2">
        Pending reverts have not been scanned yet.
      </Typography>
    );
  }

  if (reverts.data.pending.length === 0) {
    return (
      <Typography color="text.secondary" variant="body2">
        {`No revert of a release candidate commit is missing from ${reverts.data.branch}.`}
      </Typography>
    );
  }

  return (
    <TableContainer component={Paper} variant="outlined">
      <Table aria-label="Pending reverts" size="small">
        <TableHead>
          <TableRow>
            <TableCell>Reverted PR</TableCell>
            <TableCell>Title</TableCell>
            <TableCell>Revert commit</TableCell>
            <TableCell>In RC</TableCell>
            <TableCell>Status</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {reverts.data.pending.map((revert) => (
            <TableRow key={revert.revert_commit}>
              <TableCell>
                {revert.reverted_pr === null ? (
                  "unknown"
                ) : (
                  <SafeLink
                    url={revert.reverted_pr_url}
                    text={`#${revert.reverted_pr}`}
                  />
                )}
              </TableCell>
              <TableCell sx={{ maxWidth: 480, overflowWrap: "anywhere" }}>
                {revert.title}
              </TableCell>
              <TableCell sx={{ fontFamily: "monospace" }}>
                <SafeLink
                  url={revert.revert_commit_url}
                  text={revert.revert_commit.slice(0, 9)}
                />
              </TableCell>
              <TableCell>{revert.rc_tags.join(", ")}</TableCell>
              <TableCell>{label(revert.status)}</TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </TableContainer>
  );
}

export function ReleaseStepTable({
  phases,
  milestone,
  reverts,
}: {
  phases: ReleasePhase[];
  milestone: ReleaseResource<ReleaseMilestoneItems>;
  reverts: ReleaseResource<ReleaseReverts>;
}) {
  const [expandedByPhase, setExpandedByPhase] = useState<
    Record<number, boolean>
  >({});
  const [expandedStepIds, setExpandedStepIds] = useState<
    Record<string, boolean>
  >({});
  const statuses = new Map(
    phases.flatMap((phase) =>
      phase.steps.map((step) => [step.id, step.status] as const)
    )
  );

  return (
    <TableContainer component={Paper} variant="outlined">
      <Table size="small" aria-label="Release steps">
        <TableHead>
          <TableRow>
            <TableCell>ID</TableCell>
            <TableCell>Step</TableCell>
            <TableCell>RC</TableCell>
            <TableCell>Evidence</TableCell>
            <TableCell>Tier</TableCell>
            <TableCell>Status</TableCell>
          </TableRow>
        </TableHead>
        {phases.map((phase) => {
          const expanded = expandedByPhase[phase.id] ?? !phase.collapsed;
          const counted = phase.steps.filter((step) => !step.informational);
          const done = counted.filter((step) => step.status === "done").length;
          return (
            <TableBody key={phase.id}>
              <TableRow sx={{ bgcolor: "action.hover" }}>
                <TableCell
                  component="th"
                  scope="rowgroup"
                  colSpan={6}
                  sx={{ py: 0.5 }}
                >
                  <Button
                    color="inherit"
                    aria-expanded={expanded}
                    aria-label={`${expanded ? "Collapse" : "Expand"} phase ${
                      phase.id
                    }: ${phase.name}`}
                    onClick={() =>
                      setExpandedByPhase((current) => ({
                        ...current,
                        [phase.id]: !expanded,
                      }))
                    }
                    startIcon={
                      expanded ? <ExpandMoreIcon /> : <ChevronRightIcon />
                    }
                    sx={{ justifyContent: "flex-start", textAlign: "left" }}
                  >
                    <Typography component="span" fontWeight={600}>
                      Phase {phase.id}: {phase.name}
                    </Typography>
                    <Typography
                      component="span"
                      variant="body2"
                      color="text.secondary"
                      sx={{ ml: 1 }}
                    >
                      {done}/{counted.length} done
                    </Typography>
                  </Button>
                </TableCell>
              </TableRow>
              {expanded &&
                phase.steps.map((step) => {
                  const details = stepDetails(step.id);
                  const detailsExpanded = expandedStepIds[step.id] ?? false;
                  const detailsId = `step-details-${step.id}`;
                  return (
                    <Fragment key={step.id}>
                      <TableRow
                        sx={
                          step.blocking
                            ? {
                                bgcolor: (theme) =>
                                  alpha(theme.palette.error.main, 0.14),
                              }
                            : undefined
                        }
                      >
                        <TableCell>{step.id}</TableCell>
                        <TableCell sx={{ minWidth: 220 }}>
                          <Typography fontWeight={500}>{step.name}</Typography>
                          <StepGuidance step={step} statuses={statuses} />
                          {details !== null && (
                            <Button
                              aria-expanded={detailsExpanded}
                              aria-label={`${STEP_DETAILS_LABELS[details].aria} for step ${step.id}`}
                              onClick={() =>
                                setExpandedStepIds((current) => ({
                                  ...current,
                                  [step.id]: !detailsExpanded,
                                }))
                              }
                              size="small"
                              startIcon={
                                detailsExpanded ? (
                                  <ExpandMoreIcon />
                                ) : (
                                  <ChevronRightIcon />
                                )
                              }
                              sx={{ mt: 0.5 }}
                            >
                              {STEP_DETAILS_LABELS[details].button}
                            </Button>
                          )}
                        </TableCell>
                        <TableCell>
                          <ReleaseRcChip rc={step.rc} />
                        </TableCell>
                        <TableCell
                          sx={{ maxWidth: 360, overflowWrap: "anywhere" }}
                        >
                          <ReleaseEvidenceCell
                            evidence={step.evidence}
                            informational={step.informational}
                          />
                        </TableCell>
                        <TableCell>
                          <ReleaseTier tier={step.tier} />
                        </TableCell>
                        <TableCell
                          sx={
                            step.blocking
                              ? { color: "error.main", fontWeight: 600 }
                              : undefined
                          }
                        >
                          {step.informational ? (
                            "info"
                          ) : (
                            <ReleaseStatusChip status={step.status} />
                          )}
                        </TableCell>
                      </TableRow>
                      {details !== null && detailsExpanded && (
                        <TableRow>
                          <TableCell colSpan={6} id={detailsId}>
                            {details === "milestone" ? (
                              <MilestoneItems milestone={milestone} />
                            ) : (
                              <PendingReverts reverts={reverts} />
                            )}
                          </TableCell>
                        </TableRow>
                      )}
                    </Fragment>
                  );
                })}
            </TableBody>
          );
        })}
      </Table>
    </TableContainer>
  );
}
