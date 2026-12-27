import { useMutation, useQuery } from "@tanstack/react-query";
import { AlertTriangle, Check, Loader2 } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router";

import { PageHeader } from "@/components/page-header";
import { MutationAlert } from "@/components/mutation-alert";
import { SafeModeNotice } from "@/components/safe-mode-notice";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { plural } from "@/lib/format";
import { groupCollections, groupTitles } from "@/lib/group-titles";
import { queryKeys, usePrivacyStatus } from "@/lib/queries";
import { useSSE } from "@/lib/sse";
import type { UninstallResult } from "@/lib/types";

const CONFIRM_PHRASE = "uninstall shortlist";

/** A monospace, auto-scrolling log — the same shape as the run activity feed. */
function LogBox({ lines }: { lines: string[] }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    box.current?.scrollTo?.({ top: box.current.scrollHeight });
  }, [lines]);
  return (
    <div
      ref={box}
      role="log"
      aria-live="polite"
      className="max-h-64 space-y-1 overflow-y-auto rounded-md bg-muted/40 p-3 font-mono text-xs"
    >
      {/* The server's own lines carry a tick or a cross where one applies. */}
      {lines.map((line, i) => (
        <p key={i}>{line}</p>
      ))}
    </div>
  );
}

/**
 * What the uninstall will do, as counts. Labels have no count of their own: the only labels
 * Shortlist adds are on its collections, and they go with them.
 */
function PlanSummary({ result }: { result: UninstallResult }) {
  const filters = plural(result.filters_restored, "share filter");
  return (
    <p className="font-medium">
      Removes Shortlist&rsquo;s entries from {filters}, deletes {plural(result.collections_deleted.length, "collection")} and
      switches off {plural(result.rows_disabled, "row")}.
    </p>
  );
}

/** The collections the preview will delete, by library and person. A server that does not send the
 *  per-collection detail still gets its titles. */
function CollectionsToDelete({ result }: { result: UninstallResult }) {
  const detail = result.collections_detail ?? [];
  if (detail.length === 0) {
    return result.collections_deleted.length > 0 ? (
      <p className="text-muted-foreground">{groupTitles(result.collections_deleted).join(", ")}</p>
    ) : null;
  }
  return (
    <div className="space-y-3 py-2">
      {groupCollections(detail).map(({ library, people }) => (
        <section key={library} className="space-y-1">
          <h3 className="text-sm font-medium">{library}</h3>
          <ul className="space-y-0.5 text-muted-foreground">
            {people.map(({ person, titles }) => (
              <li key={person} className="flex flex-wrap gap-x-2">
                <span className="text-foreground">{person}</span>
                <span>{titles.join(", ")}</span>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

/**
 * The accounts uninstall could NOT put back, named. The two reasons need different things from the
 * owner — a failure is worth retrying, a departed account never will be — so they are never merged
 * into one count. Silence here is how issue #96 would have looked if it had been fixed by simply
 * swallowing the error.
 */
function AccountsNotRestored({
  result,
  preview = false,
}: {
  result: UninstallResult;
  preview?: boolean;
}) {
  const { filters_failed: failed, filters_unreachable: unreachable } = result;
  const skipped = result.filters_skipped;
  if (!failed.length && !unreachable.length && !skipped.length) return null;
  const names = (rows: { user: string }[]) =>
    rows.map((r) => r.user).join(", ");
  return (
    <div className="space-y-2 rounded-md border border-warning/40 bg-warning/5 p-3 text-sm">
      {failed.length > 0 && (
        <p>
          <span className="font-medium">Could not be restored:</span>{" "}
          {names(failed)}.{" "}
          {failed.length === 1
            ? "Their share filter still carries"
            : "Their share filters still carry"}{" "}
          the entries Shortlist added. The event log says why. Run the uninstall again to retry.
        </p>
      )}
      {unreachable.length > 0 && (
        <p>
          <span className="font-medium">plex.tv didn&rsquo;t list:</span>{" "}
          {names(unreachable)}.{" "}
          {preview
            ? "Your records say they are still on this server, so plex.tv may have returned an incomplete list. Wait a few minutes and try again."
            : "Your records say they are still on this server, so their share filters still carry the entries Shortlist added. Run the uninstall again to retry."}
        </p>
      )}
      {skipped.length > 0 && (
        <p>
          <span className="font-medium">No longer on this server:</span>{" "}
          {names(skipped)}.{" "}
          {skipped.length === 1
            ? "Their Plex account has"
            : "Their Plex accounts have"}{" "}
          left the share, so Shortlist can no longer reach their settings.
          Nothing to do.
        </p>
      )}
    </div>
  );
}

function DoneLinks() {
  return (
    <div className="flex flex-wrap gap-2 pt-1">
      <Button asChild>
        <Link to="/">Go to dashboard</Link>
      </Button>
      <Button asChild variant="outline">
        <Link to="/settings">Back to settings</Link>
      </Button>
    </div>
  );
}

/**
 * The full Uninstall flow on its own page (not a modal), with a live per-step log streamed over SSE
 * so the owner sees exactly what's happening — restoring each user's filter, deleting each
 * collection, switching rows off — while it runs, then a completion summary.
 */
export function UninstallPage() {
  const [typed, setTyped] = useState("");
  const [log, setLog] = useState<string[]>([]);
  const inputId = useId();
  const confirmed = typed.trim().toLowerCase() === CONFIRM_PHRASE;

  // The dry run IS the page: the counts are what the confirm acts on, so it loads on arrival and
  // the confirm stays locked until it has. Not cached between visits — the counts must be current.
  const preview = useQuery({
    queryKey: queryKeys.uninstallPreview,
    queryFn: () => api.uninstall(true),
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const uninstall = useMutation({ mutationFn: () => api.uninstall(false) });

  // The live log: each `uninstall.progress` event streamed from the server is one line.
  useSSE({
    onUninstallProgress: (event) => setLog((prev) => [...prev, event.label]),
  });

  // Shortlist's own record, served with the privacy reading, so it is there when plex.tv is down.
  const snapshots = usePrivacyStatus().data?.snapshots_kept;
  const running = uninstall.isPending;
  const done = uninstall.isSuccess ? uninstall.data : null;

  return (
    <div className="space-y-6">
      <PageHeader
        title={
          <>
            <Link to="/settings" className="font-normal text-muted-foreground hover:text-foreground">
              Settings
            </Link>
            <span className="font-normal text-faint-foreground">{" / "}</span>
            Uninstall Shortlist
          </>
        }
      />

      {snapshots !== undefined && !done && (
        <p className="text-sm text-muted-foreground">
          Shortlist has a copy of {snapshots === 1 ? "1 person’s share filter" : `${snapshots} people’s share filters`} from
          before it first changed {snapshots === 1 ? "it" : "them"}.
        </p>
      )}

      {done?.dry_run ? (
        <Card>
          <CardContent className="space-y-3 pt-6">
            <SafeModeNotice />
            <AccountsNotRestored result={done} preview />
            {log.length > 0 && <LogBox lines={log} />}
            <DoneLinks />
          </CardContent>
        </Card>
      ) : done ? (
        <Card>
          <CardContent className="space-y-3 pt-6">
            {done.filters_failed.length > 0 ||
            done.filters_unreachable.length > 0 ? (
              <p className="flex items-start gap-2 text-lg font-medium text-warning">
                <AlertTriangle className="mt-1 shrink-0" aria-hidden="true" />{" "}
                Uninstall finished, with
                some accounts left to retry
              </p>
            ) : !done.filters_flushed ? (
              <p className="flex items-start gap-2 text-lg font-medium text-warning">
                <AlertTriangle className="mt-1 shrink-0" aria-hidden="true" />{" "}
                Uninstall finished, but Plex may not have applied it yet
              </p>
            ) : (
              <p className="flex items-center gap-2 text-lg font-medium text-success">
                <Check aria-hidden="true" /> Uninstall complete
              </p>
            )}
            <p className="text-sm text-muted-foreground">
              {plural(done.filters_restored, "share filter")} restored,{" "}
              {plural(done.collections_deleted.length, "collection")} deleted and{" "}
              {plural(done.rows_disabled, "row")} switched off. {done.message} To bring rows back, turn them on again under Rows. To use another Plex server,{" "}
              <Link to="/settings/replace-server" className="text-primary underline underline-offset-4">
                connect a replacement
              </Link>
              .
            </p>
            <AccountsNotRestored result={done} />
            {log.length > 0 && <LogBox lines={log} />}
            <DoneLinks />
          </CardContent>
        </Card>
      ) : (
        <Card className="border-destructive/40">
          <CardContent className="space-y-4 pt-6">
            <p className="text-sm text-muted-foreground">
              Deletes every Shortlist row and label, removes Shortlist&rsquo;s entries from each person&rsquo;s share filters, and switches off all rows. This cannot be undone.
            </p>

            {preview.isPending && (
              <div role="status" className="space-y-2 border-y py-3 text-sm">
                <p className="text-muted-foreground">Working out what uninstall will change…</p>
                <Skeleton className="h-4 w-3/4" />
              </div>
            )}
            {preview.isError && (
              <MutationAlert
                error={preview.error}
                lead="Uninstall stays locked until this preview loads."
                fallback="Couldn’t load the preview of what uninstall will change. Try again."
                onRetry={() => void preview.refetch()}
                retryDisabled={preview.isFetching}
              />
            )}
            {preview.isError && (
              <p className="text-sm text-muted-foreground">
                Plex gone for good?{" "}
                <Link to="/settings/replace-server" className="text-primary underline underline-offset-4">
                  Connect a replacement server
                </Link>
                .
              </p>
            )}
            {preview.data && (
              <div className="space-y-1 border-y py-3 text-sm">
                <PlanSummary result={preview.data} />
                {/* Layout only: 188 collections inline put the confirm box ~3000px down. The list is
                    the same component, just folded away until asked for. */}
                {preview.data.collections_deleted.length > 0 && (
                  <details className="py-1">
                    <summary className="cursor-pointer text-muted-foreground underline-offset-4 hover:text-foreground hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
                      Show the {plural(preview.data.collections_deleted.length, "collection")} it will delete
                    </summary>
                    <CollectionsToDelete result={preview.data} />
                  </details>
                )}
                <p className="text-muted-foreground">{preview.data.message}</p>
                <div className="pt-1">
                  <AccountsNotRestored result={preview.data} preview />
                </div>
              </div>
            )}

            {running && (
              <div
                role="status"
                aria-live="polite"
                className="space-y-2 rounded-md border border-primary/30 bg-primary/5 p-3 text-sm"
              >
                <p className="flex items-center gap-2 font-medium">
                  <Loader2
                    className="h-4 w-4 shrink-0 animate-spin"
                    aria-hidden="true"
                  />
                  Uninstalling. Restoring share filters through plex.tv can take a while.
                </p>
                <LogBox lines={log.length ? log : ["Starting…"]} />
              </div>
            )}

            {!running && (
              <div className="space-y-2">
                <Label htmlFor={inputId}>
                  Type{" "}
                  <span className="font-mono text-primary">
                    {CONFIRM_PHRASE}
                  </span>{" "}
                  to confirm
                </Label>
                <Input
                  id={inputId}
                  value={typed}
                  onChange={(event) => setTyped(event.target.value)}
                  autoComplete="off"
                  spellCheck={false}
                  className="max-w-sm"
                />
              </div>
            )}

            {uninstall.isError && (
              <MutationAlert error={uninstall.error} fallback="Uninstall failed. Some accounts may not have been restored. See the server log, then run the uninstall again to retry." />
            )}

            <div className="flex flex-wrap gap-2 pt-1">
              {/* A link can't be disabled, and leaving now would lose the log and the retry list. */}
              {!running && (
                <Button asChild variant="outline">
                  <Link to="/settings">Keep Shortlist</Link>
                </Button>
              )}
              <Button
                variant="destructive"
                disabled={!confirmed || !preview.isSuccess || running}
                onClick={() => {
                  setLog([]);
                  uninstall.mutate();
                }}
              >
                {running && (
                  <Loader2 className="animate-spin" aria-hidden="true" />
                )}
                Uninstall and restore server
              </Button>
            </div>
          </CardContent>
        </Card>
      )}
    </div>
  );
}
