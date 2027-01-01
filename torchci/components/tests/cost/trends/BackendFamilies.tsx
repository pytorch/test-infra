import { Box, ButtonBase, Typography, useTheme } from "@mui/material";
import type { BackendGroup, BackendTotals } from "lib/tests/cost/backend";
import { NESTED_TOP } from "lib/tests/cost/drill";
import { fineAmountLabel } from "lib/tests/cost/query";
import { headerBandColor } from "lib/tests/headerColors";
import { useState } from "react";

const hours = (ms: number) => fineAmountLabel("hours", ms / 3_600_000);
const integer = new Intl.NumberFormat("en-US");

function Figures({ row }: { row: BackendTotals }) {
  return (
    <>
      <td>{hours(row.runner_ms)}</td>
      <td>{integer.format(row.count)}</td>
      <td>{integer.format(row.timeout_count)}</td>
      <td>{hours(row.timeout_ms)}</td>
    </>
  );
}

export default function BackendFamilies({
  group,
  inOther = false,
}: {
  group: BackendGroup;
  inOther?: boolean;
}) {
  const theme = useTheme();
  const [open, setOpen] = useState<string | undefined>(
    () =>
      group.families.find((family) =>
        family.variants.some((variant) => variant.name)
      )?.name
  );
  const [showMore, setShowMore] = useState(false);
  const cut =
    group.families.length > NESTED_TOP + 1 ? NESTED_TOP : group.families.length;
  const hidden = group.families.length - cut;
  const families = showMore ? group.families : group.families.slice(0, cut);
  const total: BackendTotals = {
    runner_ms: group.runner_ms,
    count: group.count,
    timeout_count: group.families.reduce(
      (sum, family) => sum + family.timeout_count,
      0
    ),
    timeout_ms: group.families.reduce(
      (sum, family) => sum + family.timeout_ms,
      0
    ),
  };
  return (
    <Box sx={{ pt: 1.5, borderTop: 1, borderColor: "divider" }}>
      <Typography variant="caption" color="text.secondary">
        {group.day} UTC{inOther ? " › Other backends" : ""}
      </Typography>
      <Box
        sx={{
          display: "flex",
          alignItems: "baseline",
          justifyContent: "space-between",
          gap: 1,
          flexWrap: "wrap",
        }}
      >
        <Typography component="h3" variant="subtitle1" sx={{ fontWeight: 700 }}>
          {group.backend} — Job families
        </Typography>
        <Typography variant="body2" sx={{ fontWeight: 700 }}>
          {hours(group.runner_ms).replace(/ h$/, " runner-hours")}
        </Typography>
      </Box>
      <Typography variant="body2" color="text.secondary" sx={{ mb: 1 }}>
        Ordered by total runner-hours. Timeout hours are included in the total,
        not added on top.
      </Typography>
      <Box
        sx={{
          overflowX: "auto",
          border: 1,
          borderColor: "divider",
          borderRadius: 1,
        }}
      >
        <Box
          component="table"
          aria-label={`${group.backend} job family and variant totals`}
          sx={{
            width: "100%",
            borderCollapse: "collapse",
            fontVariantNumeric: "tabular-nums",
            typography: "body2",
            "& th, & td": {
              textAlign: "right",
              px: 1.5,
              py: 0.8,
              borderBottom: 1,
              borderColor: "divider",
            },
            "& th:first-of-type, & td:first-of-type": { textAlign: "left" },
            "& thead, & tfoot": { bgcolor: headerBandColor(theme) },
            "& code": {
              bgcolor: "transparent",
              color: "inherit",
              overflowWrap: "anywhere",
            },
            "& thead th, & td:not(:first-of-type)": { whiteSpace: "nowrap" },
            "& tfoot td": { fontWeight: 700, borderBottom: 0 },
          }}
        >
          <thead>
            <tr>
              <th scope="col">Job family / variant</th>
              <th scope="col">Runner-hours</th>
              <th scope="col">Jobs</th>
              <th scope="col">Timed out</th>
              <th
                scope="col"
                title="Only jobs GitHub explicitly marked as timed out"
              >
                Hours from timeouts
              </th>
            </tr>
          </thead>
          {families.map((family) => {
            const expandable = family.variants.some(
              (variant) => variant.name !== ""
            );
            const expanded = expandable && open === family.name;
            return (
              <tbody key={family.name}>
                <Box component="tr" sx={{ fontWeight: 650 }}>
                  <td>
                    {expandable ? (
                      <ButtonBase
                        aria-expanded={expanded}
                        onClick={() =>
                          setOpen(expanded ? undefined : family.name)
                        }
                        sx={{
                          textAlign: "left",
                          "&.Mui-focusVisible": {
                            outline: `2px solid ${theme.palette.primary.main}`,
                          },
                        }}
                      >
                        <Box
                          component="span"
                          aria-hidden
                          sx={{ width: "1.3em", flexShrink: 0 }}
                        >
                          {expanded ? "▾" : "▸"}
                        </Box>
                        <code>{family.name}</code>
                      </ButtonBase>
                    ) : (
                      <Box component="code" sx={{ pl: "1.3em" }}>
                        {family.name}
                      </Box>
                    )}
                  </td>
                  <Figures row={family} />
                </Box>
                {expanded &&
                  family.variants.map((variant) => (
                    <Box
                      component="tr"
                      key={variant.name}
                      sx={{
                        color: "text.secondary",
                        bgcolor: "action.hover",
                        "& td:first-of-type": { pl: 4.5 },
                      }}
                    >
                      <td>
                        <code>{variant.name || "No matrix variant"}</code>
                      </td>
                      <Figures row={variant} />
                    </Box>
                  ))}
              </tbody>
            );
          })}
          {hidden > 0 && (
            <tbody>
              <tr>
                <td colSpan={5}>
                  <ButtonBase
                    aria-expanded={showMore}
                    onClick={() => setShowMore(!showMore)}
                    sx={{
                      gap: 0.5,
                      color: "text.secondary",
                      "&.Mui-focusVisible": {
                        outline: `2px solid ${theme.palette.primary.main}`,
                      },
                    }}
                  >
                    <span aria-hidden>{showMore ? "▾" : "▸"}</span>
                    {showMore
                      ? "Show fewer job families"
                      : `${integer.format(hidden)} more job families`}
                  </ButtonBase>
                </td>
              </tr>
            </tbody>
          )}
          <tfoot>
            <tr>
              <td>{group.backend} total</td>
              <Figures row={total} />
            </tr>
          </tfoot>
        </Box>
      </Box>
    </Box>
  );
}
