import { Box, Link, useTheme } from "@mui/material";
import { costPagePath } from "lib/api/tests/cost/page";
import { growthPagePath } from "lib/tests/cost/growthUrl";
import { accentTextColor } from "lib/tests/headerColors";
import NextLink from "next/link";

// The cost page's views, in the order the sub-tabs set them.
export type CostView = "overview" | "growth";

const VIEWS: readonly {
  id: CostView;
  label: string;
  path: (_repo: string) => string;
}[] = [
  { id: "overview", label: "Overview", path: costPagePath },
  { id: "growth", label: "Growth", path: growthPagePath },
];

// The cost page's sub-tabs under the hub's row (HubTabs): Overview, the
// runner-hours page, and Growth, an owner's push:main hours per commit
// against a baseline. Links, as the hub's tabs are, each to its view
// without parameters (so on its own default split), quieter than the row's:
// smaller words and a thin rule in the accent under the view's own. Until
// the repository is known they hold their places and lead nowhere.
export default function CostTabs({
  repo,
  current,
}: {
  repo: string | undefined;
  current: CostView;
}) {
  const theme = useTheme();
  const accentText = accentTextColor(theme);
  return (
    <Box
      component="nav"
      aria-label="Cost views"
      sx={{
        display: "flex",
        gap: 0.5,
        height: 40,
        borderBottom: `1px solid ${theme.palette.divider}`,
      }}
    >
      {VIEWS.map((view) => {
        const here = view.id === current;
        const sx = {
          position: "relative",
          display: "flex",
          alignItems: "center",
          px: 1.75,
          fontSize: 14,
          fontWeight: 500,
          letterSpacing: "0.01em",
          color: here ? accentText : theme.palette.text.secondary,
          "&:hover": {
            color: here ? accentText : theme.palette.text.primary,
            backgroundColor: theme.palette.action.hover,
          },
          "&::after": here
            ? {
                content: '""',
                position: "absolute",
                left: 0,
                right: 0,
                bottom: -1,
                height: 2,
                backgroundColor: theme.palette.primary.main,
              }
            : undefined,
          "&:focus-visible": {
            outline: `2px solid ${theme.palette.primary.main}`,
            outlineOffset: -2,
            borderRadius: "4px",
          },
        } as const;
        return repo === undefined ? (
          <Box key={view.id} component="span" sx={sx}>
            {view.label}
          </Box>
        ) : (
          <Link
            key={view.id}
            component={NextLink}
            href={view.path(repo)}
            prefetch={false}
            underline="none"
            aria-current={here ? "page" : undefined}
            sx={sx}
          >
            {view.label}
          </Link>
        );
      })}
    </Box>
  );
}
