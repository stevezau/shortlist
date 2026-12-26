import type { FailedRowKind } from "@/lib/runs/run-format";
import type { RunDetail, RunUserResult } from "@/lib/types";

/** A copy-pasteable GitHub-issue body for a row that failed in a run. */
export function githubIssueSnippet(
  run: RunDetail,
  result: Pick<RunUserResult, "slug" | "status" | "shareable_error">,
  kind: FailedRowKind = "person",
): string {
  return [
    "### Shortlist run error",
    "",
    `- Run: #${run.id} (${run.trigger}${run.dry_run ? ", dry-run" : ""})`,
    `- Started: ${run.started_at ?? "unknown"}`,
    `- ${kind === "shared" ? "Row" : "User"}: ${result.slug}`,
    `- Status: ${result.status}`,
    "",
    "```",
    // The server's masked copy: a raw Plex error carries the server's address.
    result.shareable_error ?? "(no error message)",
    "```",
  ].join("\n");
}
