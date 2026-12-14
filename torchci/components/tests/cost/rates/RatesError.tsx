import { Alert, Button } from "@mui/material";
import type { RatesSet } from "lib/api/tests/cost/contracts";

// Rates files that could not be read, picked or dropped: the reason, and
// whether the rates loaded before are kept, in the hub's alert under the
// row, as a choice that fails to load is said there (LoadError), with a
// Dismiss button in place of Retry: the files are the reader's to fix.
export default function RatesError({
  rates,
  error,
  onDismiss,
}: {
  // The rates still loaded, if any: a bad file leaves them as they were.
  rates: RatesSet | null;
  error: string;
  onDismiss: () => void;
}) {
  return (
    <Alert
      severity="error"
      action={
        <Button color="inherit" size="small" onClick={onDismiss}>
          Dismiss
        </Button>
      }
    >
      {rates === null
        ? "Couldn't read the rates files."
        : `Kept ${rates.file}.`}{" "}
      {error}
    </Alert>
  );
}
