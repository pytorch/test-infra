import { Box, Tooltip, Typography, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";

// What the tests page has that this page lacks, as its tooltip lists them.
export const TESTS_PAGE_FEATURES = [
  "Test-level results",
  "Job timeline",
  "GreenLight verdict",
  "Faster load",
] as const;

// The tests page of a commit: the same path under /tests.
export function testsPageHref(
  repoOwner: string,
  repoName: string,
  sha: string
): string {
  return `/tests/${repoOwner}/${repoName}/commit/${sha}`;
}

// The tooltip's list: one short line a feature.
export function TestsPageFeatures() {
  return (
    <Box component="ul" sx={{ m: 0, pl: 2 }}>
      {TESTS_PAGE_FEATURES.map((feature) => (
        <Typography component="li" variant="caption" key={feature}>
          {feature}
        </Typography>
      ))}
    </Box>
  );
}

// A small "New" badge after the link, in the theme's primary color on a
// faint tint of it, in either mode.
function NewBadge() {
  const theme = useTheme();
  return (
    <Box
      component="span"
      sx={{
        ml: 0.75,
        px: 0.75,
        py: "1px",
        borderRadius: "999px",
        fontSize: "0.7em",
        fontWeight: 600,
        letterSpacing: "0.04em",
        textTransform: "uppercase",
        verticalAlign: "middle",
        color: "primary.main",
        backgroundColor: alpha(
          theme.palette.primary.main,
          theme.palette.mode === "dark" ? 0.2 : 0.1
        ),
      }}
    >
      New
    </Box>
  );
}

// The commit's tests page, beside its GitHub and Phabricator links: a plain
// link like theirs, a "New" badge, and what the page adds in its tooltip.
export default function TestsPageLink({ href }: { href: string }) {
  return (
    <Tooltip title={<TestsPageFeatures />} placement="bottom-start">
      <span>
        <a href={href}>Tests page</a>
        <NewBadge />
      </span>
    </Tooltip>
  );
}
