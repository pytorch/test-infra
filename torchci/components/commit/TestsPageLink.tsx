import { Box, useTheme } from "@mui/material";
import { alpha } from "@mui/material/styles";

// The tests page of a commit: the same path under /tests.
export function testsPageHref(
  repoOwner: string,
  repoName: string,
  sha: string
): string {
  return `/tests/${repoOwner}/${repoName}/commit/${sha}`;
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
// link like theirs, with a "New" badge after it.
export default function TestsPageLink({ href }: { href: string }) {
  return (
    <span>
      <a href={href}>Tests page</a>
      <NewBadge />
    </span>
  );
}
