import KeyButton from "components/tests/cost/KeyButton";
import { useEffect, useState } from "react";

export interface BriefKeyProps {
  // The brief's Markdown, made when pressed (null: nothing to brief).
  brief: () => string | null;
  label?: string;
}

// "Copy agent brief": puts the trigger's Markdown brief (its evidence, the
// read-only sources, the Finding schema and a snapshot of the inputs) on
// the clipboard. The page never runs an agent; it says Copied or Copy
// failed for a moment.
export default function BriefKey({
  brief,
  label = "Copy agent brief",
}: BriefKeyProps) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  useEffect(() => {
    if (state === "idle") return;
    const t = setTimeout(() => setState("idle"), 2000);
    return () => clearTimeout(t);
  }, [state]);
  const copy = () => {
    const text = brief();
    if (text === null || typeof navigator === "undefined") {
      setState("failed");
      return;
    }
    Promise.resolve(navigator.clipboard?.writeText(text)).then(
      () => setState(navigator.clipboard ? "copied" : "failed"),
      () => setState("failed")
    );
  };
  return (
    <KeyButton
      title="Copy a Markdown brief for an agent: the evidence, the read-only sources, the Finding it returns and a snapshot of the inputs"
      onClick={copy}
    >
      {state === "copied"
        ? "Copied ✓"
        : state === "failed"
        ? "Copy failed"
        : label}
    </KeyButton>
  );
}
