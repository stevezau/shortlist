import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, Clock3, ShieldAlert } from "lucide-react";
import type { ReactNode } from "react";
import { useParams } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { Logo } from "@/components/brand";
import { PlexPinButton } from "@/components/plex-pin-button";
import { ErrorState } from "@/components/query-boundary";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { formatDate } from "@/lib/format";
import { queryKeys, useSession } from "@/lib/queries";

/** One headed list of the server's plain-English lines. */
function ReviewSection({ title, lines, empty }: { title: string; lines: string[]; empty: string }) {
  return (
    <section className="space-y-2">
      <h2 className="text-sm font-semibold">{title}</h2>
      {lines.length ? (
        <ul className="divide-y rounded-md border text-sm">
          {lines.map((line, index) => (
            <li key={`${index}-${line}`} className="px-3 py-3 [overflow-wrap:anywhere]">
              {line}
            </li>
          ))}
        </ul>
      ) : (
        <p className="rounded-md border px-3 py-3 text-sm text-muted-foreground">{empty}</p>
      )}
    </section>
  );
}

function ReviewFrame({ children }: { children: ReactNode }) {
  return (
    <main className="mx-auto flex min-h-screen max-w-3xl items-center px-4 py-10">
      <div className="w-full space-y-6">
        <div className="flex items-center gap-3"><Logo size="sm" /><div><p className="font-semibold">Shortlist</p><p className="text-xs text-muted-foreground">Review a change</p></div></div>
        {children}
      </div>
    </main>
  );
}

export function AssistantChangePage() {
  const { changeId = "" } = useParams();
  const queryClient = useQueryClient();
  const session = useSession();
  const change = useQuery({
    queryKey: queryKeys.assistantChange(changeId),
    queryFn: () => api.getAssistantChange(changeId),
    enabled: session.data?.authenticated === true && Boolean(changeId),
  });
  const approve = useMutation({
    mutationFn: () => api.approveAssistantChange(changeId),
    onSuccess: () => void change.refetch(),
  });

  if (session.isPending) return <ReviewFrame><Skeleton className="h-96" /></ReviewFrame>;
  if (session.isError) return <ReviewFrame><ErrorState error={session.error} onRetry={() => void session.refetch()} /></ReviewFrame>;
  if (!session.data.authenticated) {
    return (
      <ReviewFrame>
        <Card><CardHeader><CardTitle>Sign in to review this change</CardTitle><CardDescription>Use the Plex account that owns this Shortlist server. Approval is bound to this exact saved plan.</CardDescription></CardHeader><CardContent><PlexPinButton onLinked={() => void queryClient.invalidateQueries({ queryKey: queryKeys.session })} /></CardContent></Card>
      </ReviewFrame>
    );
  }
  if (change.isPending) return <ReviewFrame><Skeleton className="h-96" /></ReviewFrame>;
  if (change.isError) return <ReviewFrame><ErrorState error={change.error} onRetry={() => void change.refetch()} /></ReviewFrame>;

  const expired = new Date(change.data.expires_at) <= new Date();
  return (
    <ReviewFrame>
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="flex min-w-0 items-start gap-3"><ShieldAlert aria-hidden="true" className="mt-0.5 h-5 w-5 text-warning" /><div><CardTitle>{String(change.data.summary.description ?? "A change to Shortlist")}</CardTitle><CardDescription className="mt-1">Check what will change, and what else it affects. Your approval covers only this change.</CardDescription></div></div>
            <Badge variant={change.data.approved ? "success" : expired ? "secondary" : "warning"}>{change.data.approved ? "Approved" : expired ? "Expired" : "Needs approval"}</Badge>
          </div>
        </CardHeader>
        <CardContent className="space-y-6">
          <p className="text-sm text-muted-foreground">Review expires {formatDate(change.data.expires_at)}.</p>
          <ReviewSection title="What will change" lines={change.data.lines.change} empty="No saved settings or rows change." />
          <ReviewSection title="What it can touch" lines={change.data.lines.access} empty="Nothing beyond this change." />
          <ReviewSection title="What happens next" lines={change.data.lines.after} empty="Nothing else happens." />
          <div className="rounded-md bg-elevated px-3 py-3 text-sm text-muted-foreground"><p className="flex items-center gap-2 font-medium text-foreground"><Clock3 aria-hidden="true" className="h-4 w-4" />Approval for this change only</p><p className="mt-1">Editing this change, anything it depends on, or the connection’s permissions cancels your approval. It does not create keys or passwords, or approve later changes.</p></div>
          {approve.isError && <MutationAlert error={approve.error} fallback="Couldn’t approve this change. Try again." />}
          {approve.isSuccess && <div className="flex items-center gap-2 text-sm text-success"><CheckCircle2 aria-hidden="true" className="h-4 w-4" />Approval recorded. The assistant can now make this change, until the review expires.</div>}
          {!change.data.approved && !expired && <div className="flex justify-end border-t pt-4"><Button loading={approve.isPending} onClick={() => approve.mutate()}><CheckCircle2 aria-hidden="true" />Approve this change</Button></div>}
          <p className="break-all font-mono text-[11px] text-muted-foreground">Reference: {change.data.content_hash}</p>
        </CardContent>
      </Card>
    </ReviewFrame>
  );
}
