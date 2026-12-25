import { Check, Copy } from "lucide-react";

import { Button } from "@/components/ui/button";
import { githubIssueSnippet } from "@/lib/github";
import { friendlyError, type FailedRowKind } from "@/lib/run-format";
import type { RunDetail, RunUserResult } from "@/lib/types";
import { useCopy } from "@/lib/use-copy";

type Failure = Pick<RunUserResult, "slug" | "status"> & { error: string };

/** A row that failed in a run: what happened in words, the raw error, and a report to paste into GitHub. */
export function FailureDetails({ run, failure, kind }: { run: RunDetail; failure: Failure; kind: FailedRowKind }) {
  const { state, copy } = useCopy();

  return (
    <div role="alert" className="space-y-3 rounded-md bg-destructive/10 p-3">
      <p className="text-sm font-medium text-foreground">{friendlyError(failure.error, kind)}</p>
      {/* Raw detail is contained: it scrolls inside its own box and wraps long tokens (the encoded
          Plex uri) so it can never push the page sideways. */}
      <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-background/60 p-2.5 font-mono text-xs text-destructive-text">
        {failure.error}
      </pre>
      <Button variant="outline" size="sm" onClick={() => copy(githubIssueSnippet(run, failure, kind))}>
        {state === "copied" ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
        {state === "copied" ? "Copied" : state === "error" ? "Couldn’t copy. Try again." : "Copy for GitHub issue"}
      </Button>
    </div>
  );
}
