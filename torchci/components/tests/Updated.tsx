import { Box, Skeleton } from "@mui/material";
import { CaptionText } from "components/tests/Caption";
import { useTimeAgo } from "components/tests/TimeAgo";

// How often the health table is rebuilt, as REFRESH EVERY 15 MINUTE in
// clickhouse_db_schema/ci/000002-health-materialized-view.sql has it.
const REFRESHED_EVERY = "15 minutes";
// About as wide as "Updated 15 mins ago" (measured 136px at 14px), so the
// label's row is the same width before and after the label arrives.
const UPDATED_WIDTH = "17.5ch";

// When the table's data was last refreshed, as the table's caption
// (CaptionText): "Updated 5 mins ago" in the secondary color, at the right
// end of the caption's line above the table's top-right corner, with the
// exact time and the refresh cadence on hover. A skeleton as wide as the label holds its place until
// the first page, so the table does not move when the label appears.
export default function Updated({
  refreshedAt,
  cadence = REFRESHED_EVERY,
}: {
  refreshedAt: string | null;
  // How often the data is refreshed, for the tooltip's second sentence; null
  // for data read live, which has no cadence.
  cadence?: string | null;
}) {
  const time = useTimeAgo(refreshedAt);
  return (
    <Box sx={{ display: "flex", justifyContent: "flex-end" }}>
      <CaptionText
        title={
          time === undefined
            ? ""
            : `Refreshed ${time.when}.${
                cadence === null
                  ? ""
                  : `\nThe data is refreshed every ${cadence}.`
              }`
        }
        nowrap
      >
        {time === undefined ? (
          <Skeleton variant="text" sx={{ width: UPDATED_WIDTH }} />
        ) : (
          <>Updated {time.ago}</>
        )}
      </CaptionText>
    </Box>
  );
}
