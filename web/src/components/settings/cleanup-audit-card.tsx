import { AlertTriangle, RotateCw, ShieldCheck } from "lucide-react";
import { MutationAlert } from "@/components/mutation-alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { SettingsPanel } from "@/components/settings/section-layout";
import { Skeleton } from "@/components/ui/skeleton";
import { plural } from "@/lib/format";
import { useOwnedCollections } from "@/lib/queries";
import type { OwnedCollection } from "@/lib/types";

function CollectionRow({ row }: { row: OwnedCollection }) {
  return (
    <li className="flex items-center justify-between gap-3 border-t py-2 text-sm first:border-t-0">
      <span className="min-w-0">
        <span className="font-medium">{row.title}</span>{" "}
        <span className="ml-2 text-muted-foreground">{row.library}</span>
      </span>
      {row.orphan ? (
        <Badge variant="secondary" className="shrink-0 gap-1">
          <AlertTriangle className="h-3 w-3" aria-hidden="true" />
          no longer in the app
        </Badge>
      ) : (
        <span className="shrink-0 text-xs text-muted-foreground">
          {row.kind === "shared" ? "shared" : row.slug}
        </span>
      )}
    </li>
  );
}

/** Read-only audit: lists every Shortlist collection actually on Plex (not from the database), so the
 *  owner can confirm nothing has drifted out of sync and see exactly what a cleanup would remove. */
export function CleanupAuditCard() {
  // Never enabled: it scans every Plex collection, so only the button may run it. An enabled query would
  // scan again each time the tab regains focus.
  const audit = useOwnedCollections();

  return (
    <SettingsPanel>
      <div className="space-y-4 px-4 py-4 sm:px-5">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <p className="font-medium">Plex audit</p>
            <p className="text-sm text-muted-foreground">
              Lists every Shortlist row on Plex and flags leftovers.
            </p>
          </div>
          <Button
            variant="outline"
            onClick={() => void audit.refetch()}
            loading={audit.isFetching}
          >
            {!audit.isFetching && <RotateCw aria-hidden="true" />}
            {audit.data || audit.isError ? "Re-check" : "Check Plex"}
          </Button>
        </div>

        {audit.isFetching && !audit.data && <Skeleton className="h-24 w-full" />}

        {audit.isError && (
          <MutationAlert
            error={audit.error}
            fallback="Couldn’t read your rows from Plex. Check the connection and try again."
          />
        )}

        {/* A failed re-check keeps the last answer in the cache, and showing it would read as current. */}
        {!audit.isError &&
          audit.data &&
          (audit.data.total === 0 ? (
            <p className="text-sm text-muted-foreground">
              Shortlist has no rows on your Plex right now.
            </p>
          ) : (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center gap-2 text-sm">
                {audit.data.orphans > 0 ? (
                  <span className="flex items-center gap-1.5 font-medium text-foreground">
                    <AlertTriangle
                      className="h-4 w-4 text-warning"
                      aria-hidden="true"
                    />
                    {plural(audit.data.total, "row")} on Plex, {audit.data.orphans} whose
                    person or shared row is gone from the app (safe to remove).
                  </span>
                ) : (
                  <span className="flex items-center gap-1.5 font-medium text-foreground">
                    <ShieldCheck
                      className="h-4 w-4 text-success"
                      aria-hidden="true"
                    />
                    {plural(audit.data.total, "row")} on Plex, all in sync with the app.
                  </span>
                )}
              </div>
              <ul className="border-t">
                {audit.data.collections.map((row) => (
                  <CollectionRow key={row.rating_key} row={row} />
                ))}
              </ul>
            </div>
          ))}
      </div>
    </SettingsPanel>
  );
}
