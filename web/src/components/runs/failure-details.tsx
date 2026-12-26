import { CopyButton } from "@/components/copy-button";
import { githubIssueSnippet } from "@/lib/github";
import { friendlyError, type FailedRowKind } from "@/lib/runs/run-format";
import type { RunDetail, RunUserResult } from "@/lib/types";

type Failure = Pick<RunUserResult, "slug" | "status" | "shareable_error"> & { error: string };

/** A row that failed in a run: what happened in words, the raw error, and a report to paste into GitHub. */
export function FailureDetails({ run, failure, kind }: { run: RunDetail; failure: Failure; kind: FailedRowKind }) {
  return (
    <div role="alert" className="space-y-3 rounded-md bg-destructive/10 p-3">
      <p className="text-sm font-medium text-foreground">{friendlyError(failure.error, kind)}</p>
      {/* Raw detail is contained: it scrolls inside its own box and wraps long tokens (the encoded
          Plex uri) so it can never push the page sideways. */}
      <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-background/60 p-2.5 font-mono text-xs text-destructive-text">
        {failure.error}
      </pre>
      <CopyButton
        text={() => githubIssueSnippet(run, failure, kind)}
        label="Copy for GitHub issue"
        failedLabel="Couldn’t copy. Try again."
      />
    </div>
  );
}
