import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2, UserPlus } from "lucide-react";
import { useEffect, useEffectEvent, useRef, useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { TransferSteps } from "@/pages/watching-account";
import { EmptyState, QueryBoundary } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { api } from "@/lib/api";
import { SYNC_QUEUED_REASON } from "@/lib/people/user-sync";
import type { User, UserPatch } from "@/lib/types";
import {
  queryKeys,
  usePatchUser,
  useSetAllUsersEnabled,
  useUsers,
} from "@/lib/queries";
import { personName } from "@/lib/people/user-names";
import { profileName } from "@/lib/people/user-profile";
import { profileBlocksRows, seesEveryRow, userState } from "@/lib/people/user-state";
import { onlyTheOwner } from "@/lib/rows/placement";
import type { StepProps } from "@/pages/setup/step-props";

/** Why this person has no row, said under their name so a switched-off switch is never a mystery. */
function offReason(user: User): string {
  if (user.user_type === "owner") return "This is you. Switch on to get a row of your own.";
  if (profileBlocksRows(user)) {
    return `No row: their Plex restriction profile (${profileName(user)}) stops Shortlist hiding other people’s rows. Set it to None in Plex to give them one.${seesEveryRow(user) ? " Until then they can see everyone’s rows." : ""}`;
  }
  return "Off: no row.";
}

/**
 * Step 4 — pick users. Syncs the user list from plex.tv on entry, then a
 * toggle per user with select-all, plus the owner caveat surfaced up front.
 * It edits users directly via the API; the only wizard data it keeps is that
 * everyone has been pre-selected. Next waits for that, because leaving first
 * unmounts the step and nobody would ever be switched on. A failed or queued sync
 * holds nobody here.
 */
export function StepUsers({ data, update, setWaitingFor }: StepProps) {
  const usersQuery = useUsers();
  const patchUser = usePatchUser();
  const queryClient = useQueryClient();

  const sync = useMutation({
    mutationFn: api.syncUsers,
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.users }),
  });

  // Sync once when the step mounts so the table reflects plex.tv right now.
  const syncedRef = useRef(false);
  const syncMutate = sync.mutate;
  useEffect(() => {
    if (!syncedRef.current) {
      syncedRef.current = true;
      syncMutate();
    }
  }, [syncMutate]);

  const queued = !sync.isPending && !!sync.data?.queued;
  // "No users found" is only true of a sync that finished.
  const unread = sync.isError || queued;

  // One bulk write flips everyone in a single transaction (and optimistically in the cache), so the
  // switches respond to the click instead of to 48 sequential per-user round-trips.
  const setAll = useSetAllUsersEnabled();

  // Every write that lands settles who is on, whether it was ours or the owner's.
  const settled = () => update({ users_preselected: true });
  // `mutateAsync`, so it is recorded even when the owner has pressed Next before the answer. A refusal
  // is already on screen through `isError`, and records nothing.
  const setEveryone = (enabled: boolean) => void setAll.mutateAsync(enabled).then(settled, () => {});
  const setOne = (change: { id: number; patch: UserPatch }) =>
    void patchUser.mutateAsync(change).then(settled, () => {});

  // Users are created disabled, so a default click-through would build zero rows. Pre-select everyone
  // once per setup, and only when NOBODY is enabled yet, so an owner who turned people off is never
  // re-enabled behind their back. The ref covers this mount, the saved flag every later one.
  const autoSelectedRef = useRef(false);
  const users = usersQuery.data;
  const preselected = data.users_preselected === true;
  const preselect = useEffectEvent((everyone: User[]) => {
    if (everyone.some((u) => u.enabled)) settled();
    else setEveryone(true);
  });
  useEffect(() => {
    if (
      preselected ||
      autoSelectedRef.current ||
      !sync.isSuccess ||
      !users ||
      users.length === 0
    )
      return;
    autoSelectedRef.current = true;
    preselect(users);
  }, [preselected, sync.isSuccess, users]);

  const settling = !preselected && (sync.isIdle || sync.isPending || setAll.isPending);
  useEffect(() => {
    setWaitingFor?.(settling ? "Next unlocks when everyone has loaded" : null);
    return () => setWaitingFor?.(null);
  }, [settling, setWaitingFor]);

  const [showTransfer, setShowTransfer] = useState(false);

  return (
    <div className="space-y-6">
      {!onlyTheOwner(users) && (
        <div className="rounded-lg border border-primary/40 bg-primary/10 p-4 text-sm">
          <p className="font-medium text-primary">Server owner</p>
          <p className="mt-1 text-muted-foreground">
            Plex can&rsquo;t hide rows from the server owner, so you will see everyone&rsquo;s rows in each
            library&rsquo;s <strong>Collections</strong> tab and on the <strong>Recommended</strong> shelf.
            If you watch on this account, watch on a second Plex account instead. Shortlist can copy your
            watch history to it.
          </p>
          {/* The remedy happens HERE, while the owner is deciding whether to watch on this
              account (issue #85: told twice, found 22 rows on their shelf days later). Inline
              rather than a link: until setup completes every route redirects back to /setup.
              `TransferSteps` is the Watching account page's own flow, imported so it cannot drift. */}
          {!showTransfer ? (
            <div className="mt-3">
              <Button size="sm" variant="outline" onClick={() => setShowTransfer(true)}>
                <UserPlus className="h-4 w-4" aria-hidden="true" />
                Set that up now
              </Button>
            </div>
          ) : (
            <div className="mt-3">
              <TransferSteps />
              <Button variant="ghost" size="sm" className="mt-2" onClick={() => setShowTransfer(false)}>
                Not now
              </Button>
            </div>
          )}
        </div>
      )}

      {/* Both writes here decide who gets a row at all, and the Switch mirrors the server — so a
          rejected one has to say so rather than just springing back. */}
      {(patchUser.isError || setAll.isError) && (
        <MutationAlert
          error={patchUser.error ?? setAll.error}
          fallback="Couldn’t change who gets a row. Try again."
          onRetry={() => {
            const one = patchUser.variables;
            const all = setAll.variables;
            if (patchUser.isError && one) setOne(one);
            if (setAll.isError && all !== undefined) setEveryone(all);
          }}
        />
      )}

      {sync.isError && (
        <MutationAlert
          error={sync.error}
          fallback="Couldn’t refresh the list of people from plex.tv. Try again."
          onRetry={() => sync.mutate()}
        />
      )}
      {queued && <p className="text-sm text-muted-foreground">Not refreshed yet. {SYNC_QUEUED_REASON}</p>}

      <QueryBoundary
        query={usersQuery}
        skeleton={<Skeleton className="h-64 w-full" />}
        isEmpty={(users) => users.length === 0}
        empty={
          <EmptyState
            title={
              sync.isPending
                ? "Syncing users from plex.tv…"
                : unread
                  ? "No users loaded yet"
                  : "No users found"
            }
            hint={
              sync.isPending
                ? "Fetching your users from plex.tv."
                : unread
                  ? "Sync again to read your users from plex.tv."
                  : "Your server has no shared or managed users yet. Share it with someone on plex.tv, then sync again."
            }
            action={
              <Button
                variant="outline"
                size="sm"
                onClick={() => sync.mutate()}
                disabled={sync.isPending}
              >
                {sync.isPending && (
                  <Loader2 className="animate-spin" aria-hidden="true" />
                )}
                Sync again
              </Button>
            }
          />
        }
      >
        {(users) => (
          <div className="space-y-3">
            <div className="flex flex-wrap gap-2">
              {/* Gate each button on the ACTUAL state (from the optimistic cache), not on isPending:
                  disabling everyone triggers slow per-user Plex cleanup, and gating on isPending left
                  "Select all" dead the whole time. Now each is disabled only when it's already a no-op. */}
              <Button
                variant="outline"
                size="sm"
                onClick={() => setEveryone(true)}
                disabled={users.length > 0 && users.every((u) => u.enabled)}
              >
                Select all
              </Button>
              <Button
                variant="outline"
                size="sm"
                onClick={() => setEveryone(false)}
                disabled={users.every((u) => !u.enabled)}
              >
                Select none
              </Button>
              <Button
                variant="ghost"
                size="sm"
                onClick={() => sync.mutate()}
                disabled={sync.isPending}
              >
                {sync.isPending && (
                  <Loader2 className="animate-spin" aria-hidden="true" />
                )}
                Re-sync from plex.tv
              </Button>
            </div>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>User</TableHead>
                  <TableHead className="text-right">Gets a row</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {users.map((user) => (
                  <TableRow key={user.id}>
                    <TableCell>
                      <p className="flex flex-wrap items-baseline gap-x-2 font-medium">
                        {personName(user)}
                        {user.user_type === "managed" && (
                          <span className="text-sm font-normal text-muted-foreground">Managed account</span>
                        )}
                        {user.user_type === "owner" && (
                          <span className="text-sm font-normal text-muted-foreground">You</span>
                        )}
                        {user.cold_start && (
                          <span
                            className="text-sm font-normal text-warning"
                            title="Not enough watch history yet. Starting from popular titles."
                          >
                            Little history
                          </span>
                        )}
                      </p>
                      {userState(user) === "off" && (
                        <p className="mt-0.5 text-sm font-normal text-muted-foreground">{offReason(user)}</p>
                      )}
                    </TableCell>
                    <TableCell className="text-right">
                      <Switch
                        checked={userState(user) !== "off"}
                        disabled={profileBlocksRows(user)}
                        onCheckedChange={(enabled) => setOne({ id: user.id, patch: { enabled } })}
                        aria-label={`Give ${personName(user)} a row`}
                      />
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </QueryBoundary>
    </div>
  );
}
