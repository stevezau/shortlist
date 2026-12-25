import type { FailedRowKind } from "@/lib/run-format";
import type { RunDetail, RunUserResult } from "@/lib/types";

/** A copy-pasteable GitHub-issue body for a row that failed in a run. */
export function githubIssueSnippet(
  run: RunDetail,
  result: Pick<RunUserResult, "slug" | "status" | "error">,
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
    result.error ?? "(no error message)",
    "```",
  ].join("\n");
}
