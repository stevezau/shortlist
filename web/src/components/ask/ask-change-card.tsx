import { useIsMutating, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2 } from "lucide-react";
import { Link } from "react-router";

import { ReviewSections } from "@/components/assistant/review-section";
import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/queries";

/** A change Ask Shortlist prepared. Only "Do it" applies it. */
export function AskChangeCard({
  changeId,
  dismissed,
  onDismiss,
  onNavigate,
}: {
  changeId: string;
  dismissed: boolean;
  onDismiss: () => void;
  onNavigate: () => void;
}) {
  const queryClient = useQueryClient();
  const change = useQuery({
    queryKey: queryKeys.assistantChange(changeId),
    queryFn: () => api.getAssistantChange(changeId),
  });
  // Counted across mounts: closing the panel loses this card's state, not the change being applied.
  const applying = useIsMutating({ mutationKey: queryKeys.askApply(changeId) }) > 0;
  const apply = useMutation({
    mutationKey: queryKeys.askApply(changeId),
    mutationFn: (contentHash: string) => api.applyAskChange(changeId, contentHash),
    // Anything may have changed, and a refusal means the card itself is out of date.
    onSettled: () => void queryClient.invalidateQueries(),
  });

  if (change.isPending) return <Skeleton className="h-48 w-full" />;
  if (change.isError) {
    return (
      <MutationAlert
        error={change.error}
        fallback="Couldn’t load this change."
        onRetry={() => void change.refetch()}
      />
    );
  }

  const done = apply.isSuccess || change.data.operation_id !== null;
  const later = change.data.summary.future_effects as { first_delivery?: boolean } | undefined;
  const reachesPlexLater = later?.first_delivery === true;
  const expired = new Date(change.data.expires_at) <= new Date();
  return (
    <Card>
      <CardHeader className="p-4">
        <h3 className="text-sm font-semibold [overflow-wrap:anywhere]">
          {String(change.data.summary.description ?? "A change to Shortlist")}
        </h3>
      </CardHeader>
      <CardContent className="space-y-4 p-4 pt-0">
        <ReviewSections as="h4" lines={change.data.lines} compact />
        {/* Stays in view while the card is taller than the panel, so neither the button nor its result is below the
            fold. It sits a panel's padding lower, or the lines behind it would show underneath. */}
        <div className="sticky -bottom-4 -mx-4 -mb-4 space-y-3 rounded-b-xl border-t bg-card p-4">
          {apply.isError && <MutationAlert error={apply.error} fallback="Couldn’t make this change. Try again." />}
          {done ? (
            <p role="status" className="flex items-start gap-2 text-sm text-success">
              <CheckCircle2 aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />
              {apply.data?.status === "delivery_pending" ? (
                <span>
                  Saved. Shortlist is still working on it; follow it on{" "}
                  <Link to="/activity" onClick={onNavigate} className="underline underline-offset-4">
                    Activity
                  </Link>
                  .
                </span>
              ) : (
                <span>
                  Done.
                  {reachesPlexLater && (
                    <>
                      {" "}The row goes on Plex the next time it runs. See it on{" "}
                      <Link to="/rows" onClick={onNavigate} className="underline underline-offset-4">
                        Rows
                      </Link>
                      .
                    </>
                  )}
                </span>
              )}
            </p>
          ) : dismissed ? (
            <p className="text-sm text-muted-foreground">Not done. Nothing changed.</p>
          ) : expired ? (
            <p className="text-sm text-muted-foreground">This change has expired. Ask again.</p>
          ) : (
            <div className="flex flex-wrap justify-end gap-2">
              <Button variant="outline" size="sm" disabled={applying} onClick={onDismiss}>
                Not now
              </Button>
              <Button size="sm" loading={applying} onClick={() => apply.mutate(change.data.content_hash)}>
                Do it
              </Button>
            </div>
          )}
        </div>
      </CardContent>
    </Card>
  );
}
