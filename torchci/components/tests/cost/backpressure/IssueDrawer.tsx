import CloseRoundedIcon from "@mui/icons-material/CloseRounded";
import { Box, Drawer, IconButton, Typography, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";
import KeyButton from "components/tests/cost/KeyButton";
import type { Day } from "lib/api/tests/cost/contracts";
import { hueColors } from "lib/tests/blockColors";
import { agentBrief } from "lib/tests/cost/backpressure/brief";
import { whatChanged as evidenceOf } from "lib/tests/cost/backpressure/evidence";
import {
  perCommit,
  SPLIT_NAMES,
  SPLIT_ROLES,
} from "lib/tests/cost/backpressure/format";
import {
  type IssuePreview,
  type PreviewTab,
  previewEvent,
  surgePreview,
  sustainedPreview,
} from "lib/tests/cost/backpressure/preview";
import type {
  Approval,
  Injection,
  Prepared,
  RunResult,
  SeriesOverride,
  SeriesResult,
  SimEvent,
} from "lib/tests/cost/backpressure/types";
import { MONOSPACE_FONT_FAMILY } from "lib/tests/header";
import { HEADER_TITLE_STYLE } from "lib/tests/layout";
import {
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useMemo,
  useRef,
} from "react";
import BriefKey from "./BriefKey";
import WhatChanged from "./WhatChanged";

const WIDTH = 580;

// What a "What changed" section is drawn from: the series, the event the
// tab shows and its Issue's kind.
export interface WhatChangedContext {
  kind: PreviewTab;
  rec: SeriesResult;
  event: SimEvent;
}

export interface IssueDrawerProps {
  prep: Prepared;
  R: RunResult;
  rec: SeriesResult;
  // The opening clicked; null: closed.
  clicked: { type: string; day: Day } | null;
  tab: PreviewTab;
  onTab: (_tab: PreviewTab) => void;
  isWhatIf: (_e: SimEvent) => boolean;
  onClose: () => void;
  // "What changed": cause evidence for the event shown (numerator vs
  // denominator, signed label contributions, shape, calendar); the
  // evidence module's by default, this when given.
  whatChanged?: (_ctx: WhatChangedContext) => ReactNode;
  // In force, for the agent brief's snapshot.
  approvals?: readonly Approval[];
  injections?: readonly Injection[];
  overrides?: readonly SeriesOverride[];
}

const TABS: readonly { id: PreviewTab; label: string }[] = [
  { id: "sustained", label: "Sustained Issue" },
  { id: "surge", label: "Surge Issue" },
];

// The Issue an opening would post, previewed from the right edge (as the
// cost page's runners drawer): a tab per rule, each the series' opening of
// that rule (the one clicked, else the nearest), under a SIMULATION
// watermark and how the hours were split: the title, whether it is open or
// closed, the event's own values and the settings in force, the pooled
// days, the runner labels that changed and how (What changed, with "Copy
// agent brief"), what closes it and where it would route. Nothing is
// posted and no one is mentioned. Esc or × closes it; the focus moves to ×
// and back.
export default function IssueDrawer({
  prep,
  R,
  rec,
  clicked,
  tab,
  onTab,
  isWhatIf,
  onClose,
  whatChanged,
  approvals,
  injections,
  overrides,
}: IssueDrawerProps) {
  const theme = useTheme();
  const close = useRef<HTMLButtonElement>(null);
  const back = useRef<HTMLElement | null>(null);
  const open = clicked !== null;
  useEffect(() => {
    if (!open || typeof document === "undefined") return;
    back.current = document.activeElement as HTMLElement | null;
    close.current?.focus();
  }, [open]);
  const shut = () => {
    onClose();
    back.current?.focus?.();
  };
  const events = useMemo(
    () =>
      clicked === null
        ? null
        : {
            sustained: previewEvent(rec, "sustained", clicked),
            surge: previewEvent(rec, "surge", clicked),
          },
    [rec, clicked]
  );
  const e = events?.[tab] ?? null;
  const evidence = useMemo(
    () =>
      e === null || whatChanged !== undefined
        ? null
        : evidenceOf(R, prep, rec.key, e),
    [e, whatChanged, R, prep, rec.key]
  );
  if (clicked === null || events === null) return null;

  const preview: IssuePreview | null =
    e === null
      ? null
      : tab === "sustained"
      ? sustainedPreview(prep, R, rec, e, isWhatIf(e))
      : surgePreview(prep, R, rec, e, isWhatIf(e));

  return (
    <Drawer
      anchor="right"
      variant="persistent"
      open
      slotProps={{
        paper: {
          role: "complementary",
          "aria-label": "Issue preview",
          onKeyDown: (event: KeyboardEvent) => {
            if (event.key !== "Escape") return;
            event.preventDefault();
            event.stopPropagation();
            shut();
          },
          sx: {
            width: WIDTH,
            maxWidth: "100vw",
            p: 2.5,
            boxShadow: theme.shadows[8],
            borderLeft: `1px solid ${theme.palette.divider}`,
          },
        },
      }}
    >
      <Box
        aria-hidden
        sx={{
          position: "absolute",
          top: 220,
          left: 0,
          right: 0,
          textAlign: "center",
          transform: "rotate(-22deg)",
          fontSize: 76,
          fontWeight: 800,
          letterSpacing: "0.12em",
          color: alpha(
            theme.palette.text.primary,
            theme.palette.mode === "dark" ? 0.07 : 0.05
          ),
          pointerEvents: "none",
          userSelect: "none",
        }}
      >
        SIMULATION
      </Box>
      <IconButton
        ref={close}
        aria-label="Close (Esc)"
        onClick={shut}
        size="small"
        sx={{ position: "absolute", top: 12, right: 12 }}
      >
        <CloseRoundedIcon fontSize="small" />
      </IconButton>
      <Typography
        variant="caption"
        sx={{ ...HEADER_TITLE_STYLE, color: "text.secondary" }}
      >
        Issue preview · simulation, nothing is posted
      </Typography>
      <Typography
        variant="caption"
        component="div"
        sx={{ color: "text.secondary" }}
      >
        {`Hours split by ${SPLIT_NAMES[prep.split]} (${
          SPLIT_ROLES[prep.split]
        })`}
      </Typography>
      <Box
        role="group"
        aria-label="Issue"
        sx={{ display: "flex", gap: 0.75, mt: 1, mb: 1.5 }}
      >
        {TABS.map((t) => (
          <KeyButton
            key={t.id}
            title={
              events[t.id] === null
                ? `No ${t.id} Issue for this series with these settings`
                : `Preview the ${t.id} Issue`
            }
            active={tab === t.id}
            disabled={events[t.id] === null}
            onClick={() => onTab(t.id)}
          >
            {t.label}
          </KeyButton>
        ))}
      </Box>
      {preview === null || e === null ? (
        <Typography variant="body2" color="text.secondary">
          No {tab} Issue for this series with these settings.
        </Typography>
      ) : (
        <Body
          preview={preview}
          whatChanged={
            whatChanged
              ? whatChanged({ kind: tab, rec, event: e })
              : evidence && <WhatChanged wc={evidence} />
          }
          brief={
            <BriefKey
              brief={() =>
                agentBrief({
                  R,
                  prep,
                  seriesKey: rec.key,
                  event: e,
                  evidence,
                  approvals,
                  injections,
                  overrides,
                })?.markdown ?? null
              }
            />
          }
        />
      )}
    </Drawer>
  );
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Box component="section" aria-label={title} sx={{ mt: 2 }}>
      <Typography
        variant="caption"
        component="h4"
        sx={{
          ...HEADER_TITLE_STYLE,
          m: 0,
          mb: 0.5,
          letterSpacing: "0.06em",
          color: "text.secondary",
        }}
      >
        {title}
      </Typography>
      {children}
    </Box>
  );
}

function Body({
  preview,
  whatChanged,
  brief,
}: {
  preview: IssuePreview;
  whatChanged: ReactNode;
  brief: ReactNode;
}) {
  const theme = useTheme();
  const state = hueColors(theme, preview.open ? "red" : "green");
  const table = {
    width: "100%",
    borderCollapse: "collapse",
    typography: "body2",
    fontVariantNumeric: "tabular-nums",
    "& th": {
      textAlign: "right",
      fontWeight: 500,
      color: "text.secondary",
      borderBottom: `1px solid ${theme.palette.divider}`,
      px: 0.75,
      py: 0.5,
      whiteSpace: "nowrap",
    },
    "& td": { textAlign: "right", px: 0.75, py: 0.375, verticalAlign: "top" },
    "& th:first-of-type, & td:first-of-type": { textAlign: "left", pl: 0 },
  } as const;
  return (
    <>
      <Typography
        variant="h6"
        component="h3"
        sx={{ pr: 4, lineHeight: 1.3, fontSize: "1.05rem" }}
      >
        {preview.title}
      </Typography>
      <Box
        sx={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          gap: 0.75,
          mt: 1,
        }}
      >
        <Box
          component="span"
          sx={{
            px: 1,
            borderRadius: "11px",
            lineHeight: "22px",
            fontWeight: 600,
            typography: "body2",
            backgroundColor: state.background,
            color: state.text,
          }}
        >
          {preview.open ? "Open" : "Closed"}
        </Box>
        <Typography variant="body2" color="text.secondary">
          {preview.state}
        </Typography>
      </Box>
      <Box sx={{ display: "flex", flexWrap: "wrap", gap: 0.5, mt: 0.75 }}>
        {preview.tags.map((t) => (
          <Box
            key={t}
            component="span"
            sx={{
              px: 0.75,
              borderRadius: "9px",
              border: `1px solid ${alpha(
                t === "what-if"
                  ? theme.palette.primary.main
                  : theme.palette.text.secondary,
                0.6
              )}`,
              color:
                t === "what-if" ? theme.palette.primary.main : "text.secondary",
              typography: "caption",
              lineHeight: "16px",
            }}
          >
            {t}
          </Box>
        ))}
      </Box>
      <Typography variant="body2" component="p" sx={{ mt: 1.5, mb: 0 }}>
        {preview.lead}
      </Typography>

      <Section title="This event">
        <Box component="table" sx={table}>
          <tbody>
            {preview.rows.map((r) => (
              <tr key={r.label}>
                <Box component="td" sx={{ color: "text.secondary" }}>
                  {r.label}
                </Box>
                <Box component="td" sx={{ fontWeight: r.strong ? 600 : 400 }}>
                  {r.value}
                </Box>
                <Box
                  component="td"
                  sx={{ color: "text.secondary", whiteSpace: "nowrap" }}
                >
                  {r.note ?? ""}
                </Box>
              </tr>
            ))}
          </tbody>
        </Box>
        <Typography
          variant="caption"
          component="p"
          sx={{ m: 0, mt: 0.75, color: "text.secondary", lineHeight: 1.5 }}
        >
          {preview.rule}
          <br />
          {preview.baseline}
        </Typography>
      </Section>

      {whatChanged ? (
        <Section title="What changed">
          {whatChanged}
          <Box sx={{ mt: 1 }}>{brief}</Box>
        </Section>
      ) : (
        <Box sx={{ mt: 2 }}>{brief}</Box>
      )}

      {!whatChanged && (
        <Section title="Largest changes by runner label">
          {preview.changes.length === 0 ? (
            <Typography variant="body2" color="text.secondary">
              No runner-label figures for these days.
            </Typography>
          ) : (
            <Box component="table" sx={table}>
              <thead>
                <tr>
                  <th>Runner label</th>
                  <th>{preview.changeHeads[0]}</th>
                  <th>{preview.changeHeads[1]}</th>
                  <th>Change</th>
                </tr>
              </thead>
              <tbody>
                {preview.changes.map((c) => (
                  <tr key={c.label}>
                    <Box
                      component="td"
                      sx={{
                        fontFamily: MONOSPACE_FONT_FAMILY,
                        fontSize: "0.75rem",
                        wordBreak: "break-all",
                      }}
                    >
                      {c.label}
                    </Box>
                    <td>{perCommit(c.base)}</td>
                    <td>{perCommit(c.now)}</td>
                    <Box component="td" sx={{ fontWeight: 600 }}>
                      {c.change >= 0 ? "+" : ""}
                      {perCommit(c.change)}
                    </Box>
                  </tr>
                ))}
              </tbody>
            </Box>
          )}
          <Typography variant="caption" color="text.secondary">
            h/commit, each set of days pooled over its own pushes.
          </Typography>
        </Section>
      )}

      <Section title="What closes it">
        <Box component="ul" sx={{ m: 0, pl: 2.5, typography: "body2" }}>
          {preview.closes.map((c) => (
            <li key={c}>{c}</li>
          ))}
        </Box>
      </Section>

      <Section title="Routing">
        <Typography variant="body2" component="p" sx={{ m: 0 }}>
          {preview.routing.map((tk, k) =>
            tk.value ? (
              <Box
                key={k}
                component="code"
                sx={{ fontFamily: MONOSPACE_FONT_FAMILY, fontSize: "0.8rem" }}
              >
                {tk.text}
              </Box>
            ) : (
              <span key={k}>{tk.text}</span>
            )
          )}
        </Typography>
      </Section>
    </>
  );
}
