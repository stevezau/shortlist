import { plural, runStatusLabel } from "@/lib/format";
import { hasPrivacyWarning, privacyWarnings } from "@/lib/runs/run-privacy";
import type { Run } from "@/lib/types";

export type RunHealth = { tone: "ok" | "warn" | "error" | "neutral"; label: string; warnings: number };

/**
 * What a run's result is called, everywhere it is named: the Runs list, the run page, the dashboard.
 *
 * "OK · N warnings" is derived, not a server status (see {@link hasPrivacyWarning}), so every
 * surface has to go through here or one of them says "OK" for a run another calls a warning.
 */
export function runHealth(run: { status: string; privacy?: Run["privacy"] }): RunHealth {
  if (run.status === "error") return { tone: "error", label: "Failed", warnings: 0 };
  if (run.status === "ok") {
    if (!hasPrivacyWarning(run)) return { tone: "ok", label: "OK", warnings: 0 };
    const warnings = privacyWarnings(run.privacy).length;
    return { tone: "warn", label: `OK, ${plural(warnings, "warning")}`, warnings };
  }
  return { tone: "neutral", label: runStatusLabel(run.status), warnings: 0 };
}
