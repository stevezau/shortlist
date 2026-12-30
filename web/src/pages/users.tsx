import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowUpDown, Eye, Info, Search, ShieldCheck, UserPlus } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate } from "react-router";

import { toast } from "sonner";

import { MutationAlert } from "@/components/mutation-alert";
import { HeaderPopover } from "@/components/layout/header-popover";
import { OwnerNote } from "@/components/owner-note";
import { PageHeader } from "@/components/page-header";
import { QueryBoundary, EmptyState } from "@/components/query-boundary";
import { Segmented } from "@/components/fields/segmented";
import { UserAvatar } from "@/components/user-avatar";
import { AutoEnableCard } from "@/components/users/auto-enable-card";
import { NOBODY_CHECKED, seesRows, storedNotApplied } from "@/lib/privacy/privacy-words";
import {
  ColdStartBadge,
  DepartedBadge,
  SharingUntouchedBadge,
} from "@/components/user-badges";
import { Select } from "@/components/ui/select";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { GatedSwitch } from "@/components/ui/gated-switch";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { SYNC_QUEUED_REASON } from "@/lib/people/user-sync";
import { api, apiErrorMessage } from "@/lib/api";
import { noRequestSource } from "@/lib/rows/row-kinds";
import { exposureSentence, nobodyChecked, rowsNotHidden } from "@/lib/privacy/privacy-attention";
import { accountHasProblem, accountSummary, hidesEveryRow, KNOWN_SUMMARIES } from "@/lib/privacy/privacy-grid";
import { knownState, PRIVACY_STATES } from "@/lib/privacy/privacy-states";
import { profileName, restrictedTitle, USER_TYPE_LABEL } from "@/lib/people/user-profile";
import { profileBlocksRows, userState, type UserState } from "@/lib/people/user-state";
import type { AccountPrivacy, Collection, PrivacyStatus, RowSources, User } from "@/lib/types";
import { formatDate, plural, timeAgo, people } from "@/lib/format";
import { dayTime } from "@/lib/when";
import { coarseHitArea } from "@/lib/hit-area";
import {
  queryKeys,
  useCollections,
  usePrivacyStatus,
  useRemoveUser,
  useRequestRowSources,
  useSetAllUsersEnabled,
  usePatchUser,
  useUsers,
} from "@/lib/queries";
import { byName, personName } from "@/lib/people/user-names";

type PrivacyQuery = { data?: PrivacyStatus; isPending: boolean; isError: boolean; error: unknown };

function accountOf(user: User, privacy: PrivacyQuery): AccountPrivacy | undefined {
  return privacy.data?.accounts.find((a) => a.user_id === user.id);
}

/** A queued change waits for the run in flight, or for Plex to answer. */
const WHEN_PLEX_IS_FREE = "when Shortlist can write to Plex, for example after the current run";

/** The run's own figures cover only profiled and departed accounts; the live reading covers the rest. */
function needsAttention(user: User, privacy: PrivacyQuery): boolean {
  const account = accountOf(user, privacy);
  return Boolean(
    user.restriction_profile ||
      user.unhidden_rows ||
      user.departed ||
      (account && privacy.data && accountHasProblem(account, privacy.data)),
  );
}

type StatusFilter = "all" | "attention" | UserState;

const STATUS_FILTERS: readonly { value: StatusFilter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "attention", label: "Needs attention" },
  { value: "on", label: "On" },
  { value: "paused", label: "Paused" },
  { value: "off", label: "Off" },
];

function matchesStatus(user: User, filter: StatusFilter, privacy: PrivacyQuery): boolean {
  if (filter === "all") return true;
  if (filter === "attention") return needsAttention(user, privacy);
  return userState(user) === filter;
}

/** Paused is the one state the switch can't show. */
function StateNote({ user }: { user: User }) {
  if (userState(user) !== "paused") return null;
  return (
    <span
      data-testid="user-state"
      className="text-warning"
      title="Their rows are off Home and Recommended and stop updating until you resume them."
    >
      Paused
    </span>
  );
}

/** Plex's own parental-control profile: a fact about the account, not a fault, so it is never red. */
function RestrictedNote({ user }: { user: User }) {
  if (!user.restriction_profile) return null;
  const blocks = profileBlocksRows(user);
  return (
    <span data-testid="restricted-pill" title={blocks ? restrictedTitle(user) : undefined}>
      {blocks ? `No row: ${profileName(user)} restriction profile` : `${profileName(user)} restriction profile`}
    </span>
  );
}

/** The words for an account that is not `hidesEveryRow`. Every branch says something. */
function privacyWords(account: AccountPrivacy, status: PrivacyStatus): string {
  const counts = accountSummary(account, status);
  if (account.state === "owner") return PRIVACY_STATES.owner.label;
  if (account.state === "hiding") {
    if (counts.stored_not_applied > 0) return storedNotApplied(counts.stored_not_applied);
    if (counts.unknown > 0) return `${plural(counts.unknown, "row")} not checked`;
    return PRIVACY_STATES.unknown.label;
  }
  return PRIVACY_STATES[knownState(account.state)].label;
}

/**
 * One person's privacy, in a warning sentence, unless their account is `hidesEveryRow`. A reading that
 * is loading or failed is said once above the list, so nothing is repeated here then.
 */
function PrivacyNote({ user, privacy }: { user: User; privacy: PrivacyQuery }) {
  const data = privacy.data;
  if (!data || data.error || data.rows_error) {
    // The last run is the only evidence left. Its count is of collections, one per library, so none is given.
    return user.unhidden_rows > 0 ? (
      <span className="text-warning">The last run found they could see other people’s rows</span>
    ) : null;
  }
  const account = accountOf(user, privacy);
  if (!account) {
    // A departed person has no share left to read, and "Left the server" already says why.
    return user.departed ? null : <span className="text-warning">No share on plex.tv, so privacy isn’t checked</span>;
  }
  if (hidesEveryRow(account, data)) return null;
  // "Sharing untouched" already says it.
  if (account.state === "left_alone" && !user.manage_sharing) return null;

  const exposed = rowsNotHidden(account, data);
  const refused = account.state === "refused_by_plex";
  const name = personName(user);
  const sentence = exposed > 0 ? exposureSentence(name, account, data) : "";
  const sees = nobodyChecked(account, data) ? NOBODY_CHECKED : `${seesRows(exposed)} not theirs`;
  return (
    <span className="text-warning">
      {refused && exposed > 0 ? null : <>{privacyWords(account, data)}, </>}
      {exposed > 0 && <span title={sentence}>{sees}, </span>}
      <Link
        to={refused && exposed > 0 ? `/users/${user.id}` : "/privacy"}
        aria-label={sentence ? `${sentence}, how to fix it` : `${name}: ${privacyWords(account, data)}. See Privacy`}
        className="whitespace-nowrap underline underline-offset-2"
      >
        {refused && exposed > 0 ? "How to fix in Plex" : "See Privacy"}
      </Link>
    </span>
  );
}

/** One line above the list for anything that leaves privacy, or a column, unknown. */
function ReadNotes({
  privacy,
  collections,
  requestSources,
}: {
  privacy: PrivacyQuery & { refetch: () => unknown };
  collections: CollectionsQuery;
  requestSources: SourcesQuery;
}) {
  const data = privacy.data;
  const unsynced = data?.accounts.filter((a) => a.user_id === null && a.state !== "owner").length ?? 0;
  const failure = privacy.isError ? apiErrorMessage(privacy.error, "") : (data?.error ?? "");
  let words: string | null = null;
  if (!data && privacy.isPending) words = null; // `LoadingNote` says it, without moving the list
  else if (!data) words = `Couldn’t read plex.tv, so this list can’t say who can see whose row. ${failure}`;
  else if (data.error) words = `Couldn’t read plex.tv, so this list can’t say who can see whose row. ${data.error}`;
  else if (data.rows_error)
    words = `Couldn’t read your rows from Plex, so privacy can’t be checked. ${data.rows_error}`;
  else if (privacy.isError)
    words = `Couldn’t read plex.tv again, so the privacy notes are from an earlier reading. ${failure}`;
  else if (!KNOWN_SUMMARIES.includes(data.summary)) words = "Unrecognised privacy status, so check the Privacy page.";

  const failed = privacy.isError || Boolean(data?.error || data?.rows_error);
  const sources = requestSources.data;
  let requests: string | null = null;
  if (requestSources.isPending) requests = null;
  else if (requestSources.isError || !sources) requests = `${unreadableSources(sources)}.`;
  else if (sources.overseerr === "unreachable")
    requests = "Couldn’t read Overseerr, so who is linked to it isn’t known. Check it in Settings → Connections.";

  return (
    <div className="space-y-1 text-sm text-muted-foreground empty:hidden">
      {words && (
        <p role="status" className="text-warning">
          {words.trim()}{" "}
          {failed && (
            <button type="button" className="underline underline-offset-2" onClick={() => void privacy.refetch()}>
              Try again
            </button>
          )}
        </p>
      )}
      {unsynced > 0 && (
        <p className="text-warning">
          {plural(unsynced, "Plex account isn’t", "Plex accounts aren’t")} synced yet, so {unsynced === 1 ? "its" : "their"}{" "}
          privacy isn’t known. Press Add people, or check <Link to="/privacy" className="underline">Privacy</Link>.
        </p>
      )}
      {collections.isError && <p className="text-warning">Couldn’t load your rows, so the Rows column is empty. Reload the page.</p>}
      {requests && <p className="text-warning">{requests}</p>}
    </div>
  );
}

/** The reads still in flight, on one line. Centred in the 32px gap above the toolbar (its own `pt-4` and the
 *  16px before it), so the list does not move when it goes. */
function LoadingNote({ privacy, sources }: { privacy: boolean; sources: boolean }) {
  if (!privacy && !sources) return null;
  const what = [privacy && "who can see whose row", sources && "request sources"].filter(Boolean).join(" and ");
  return (
    <p role="status" className="absolute inset-x-0 -top-2 truncate text-xs leading-4 text-muted-foreground">
      Checking {what}…
    </p>
  );
}

type CollectionsQuery = { data?: Collection[]; isPending: boolean; isError: boolean };
type SourcesQuery = { data?: RowSources; isPending: boolean; isError: boolean };

/** How many switched-on rows have this person in their audience; a dash when they are Off or the rows didn't load. */
function RowsCell({ user, collections }: { user: User; collections: CollectionsQuery }) {
  if (collections.isPending) return <Skeleton className="inline-block h-4 w-6" />;
  const off = userState(user) === "off";
  if (collections.isError || !collections.data || off) {
    return (
      <span
        data-testid="user-rows"
        className="max-lg:hidden"
        title={off ? "Off: no new rows are built for them" : "Couldn’t load the rows"}
      >
        —
      </span>
    );
  }
  const count = collections.data.filter(
    (row) => row.enabled && (row.audience === "everyone" || row.audience_user_ids.includes(user.id)),
  ).length;
  return (
    <>
      <span data-testid="user-rows">{count.toLocaleString()}</span>
      <span className="lg:hidden"> {count === 1 ? "row" : "rows"},</span>
    </>
  );
}

function PicksCell({ user }: { user: User }) {
  if (user.picks_watched_30d === null) {
    return (
      <span title="Hasn’t had a pick yet" className="max-lg:hidden">
        —
      </span>
    );
  }
  return (
    <>
      <span
        title={
          user.last_pick_watched_at
            ? `Last watched a pick ${timeAgo(user.last_pick_watched_at)}`
            : "Hasn’t watched a pick yet"
        }
      >
        {user.picks_watched_30d.toLocaleString()}
      </span>
      <span className="lg:hidden"> {user.picks_watched_30d === 1 ? "pick" : "picks"} watched,</span>
    </>
  );
}

/** "Today 02:30", "Yesterday 02:30", "Fri 9 Oct 02:30" — when the last run that included the person finished. It counts dry and cancelled runs too, so it must never be labelled as a build. */
function builtAt(iso: string | null): string {
  return iso ? dayTime(iso) : "Never";
}

/** Request context for one person, from the ONE row-sources query the page makes
 *  (`useRequestRowSources("")` costs up to a few dozen HTTP calls, so never per row). Loading and
 *  failed reads are said once above the list; a linked account says nothing. */
function RequestNotes({ user, sources }: { user: User; sources: SourcesQuery }) {
  const data = sources.data;
  if (data && noRequestSource(data)) return null;
  const tag = user.requested_by_tag ? <span className="break-all">Tag: {user.requested_by_tag}</span> : null;
  if (!data || sources.isError) return tag;
  // The endpoint never fails: a configured-but-down Overseerr answers 200 with nobody linked.
  if (data.overseerr === "unreachable") return tag;
  const person = data.people.find((p) => p.user_id === user.id);
  const ready = person?.ready ?? 0;
  const to = `/users/${user.id}?tab=settings`;
  return (
    <>
      {tag}
      {data.overseerr !== "off" && !person?.linked && (
        <Link to={to} className="underline underline-offset-2 hover:text-foreground">
          {user.user_type === "managed" ? "No local Overseerr account linked" : "No Overseerr account linked"}
        </Link>
      )}
      {ready > 0 && (
        <Link
          to={`/users/${user.id}`}
          className="underline underline-offset-2 hover:text-foreground"
          title="Titles they asked for that are now on Plex"
        >
          {plural(ready, "requested title")} ready
        </Link>
      )}
    </>
  );
}

/** Why the request sources are unknown after a failed read. A failed REFETCH still has the last answer,
 *  which says which sources are configured — so an install with only Radarr/Sonarr is not told that
 *  an Overseerr it never connected is down. With no answer at all, nothing can be blamed by name. */
function unreadableSources(data: RowSources | undefined): string {
  const configured = data
    ? (
        [
          ["Overseerr", data.overseerr],
          ["Radarr", data.radarr],
          ["Sonarr", data.sonarr],
        ] as const
      )
        .filter(([, state]) => state !== "off")
        .map(([name]) => name)
    : [];
  return configured.length > 0
    ? `Couldn’t read ${configured.join("/")}`
    : "Couldn’t read the request sources";
}

type ToggleFailure = { user: User; enabled: boolean; error: unknown };

function UsersSkeleton() {
  return (
    <div className="space-y-2">
      {Array.from({ length: 6 }, (_, i) => (
        <Skeleton key={i} className="h-12 w-full" />
      ))}
    </div>
  );
}

/** Everything selection mode adds, shown for as long as it is on: ticking a person must not move the list. */
function BulkBar({
  count,
  visible,
  selectedVisible,
  busy,
  onSelectVisible,
  onClear,
  onPause,
}: {
  count: number;
  visible: number;
  selectedVisible: number;
  busy: boolean;
  onSelectVisible: (checked: boolean) => void;
  onClear: () => void;
  onPause: (paused: boolean) => void;
}) {
  const nobody = count === 0;
  return (
    <div role="group" aria-label="Selected people" className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border-strong bg-elevated px-4 py-3 lg:px-3">
      <div className="text-sm">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <label className={`flex cursor-pointer items-center gap-3 ${coarseHitArea}`}>
            <input
              type="checkbox"
              aria-label="Select visible users"
              checked={visible > 0 && selectedVisible === visible}
              ref={(box) => {
                if (box) box.indeterminate = selectedVisible > 0 && selectedVisible < visible;
              }}
              disabled={busy || visible === 0}
              onChange={(event) => onSelectVisible(event.target.checked)}
              className="size-4 shrink-0 accent-primary"
            />
            Select visible
          </label>
          <strong className="tabular-nums">{count} selected</strong>
          <button
            type="button"
            className="text-xs text-muted-foreground underline disabled:opacity-50"
            disabled={busy || nobody}
            onClick={onClear}
          >
            Clear
          </button>
        </div>
        <p className="mt-1 text-xs text-muted-foreground">
          Pausing takes their rows off Home until you resume; nothing is deleted. Off accounts stay off.
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="outline" disabled={busy || nobody} onClick={() => onPause(false)}>
          Resume rebuilding
        </Button>
        <Button size="sm" variant="outline" loading={busy} disabled={nobody} onClick={() => onPause(true)}>
          Pause rebuilding
        </Button>
      </div>
    </div>
  );
}

/** One person: a table row on a wide screen; on a phone, name and switch with one short line under it. */
function PersonRow({
  user,
  selecting,
  selected,
  selectionDisabled,
  onSelect,
  onToggle,
  onRemove,
  collections,
  privacy,
  requestSources,
}: {
  user: User;
  selecting: boolean;
  selected: boolean;
  selectionDisabled: boolean;
  onSelect: () => void;
  onToggle: (enabled: boolean) => void;
  onRemove: () => void;
  collections: CollectionsQuery;
  privacy: PrivacyQuery;
  requestSources: SourcesQuery;
}) {
  const blocked = profileBlocksRows(user);
  const name = personName(user);
  const metric = "max-lg:order-3 max-lg:!pr-1 max-lg:text-xs max-lg:text-muted-foreground lg:text-right tabular-nums";
  return (
    <TableRow
      className={`flex flex-wrap items-center px-4 py-3 lg:table-row lg:p-0 [&>td]:p-0 lg:[&>td]:px-3 lg:[&>td]:py-2.5 ${selecting && selected ? "bg-raised" : ""}`}
    >
      <TableCell className="min-w-0 flex-1 max-lg:order-1 lg:pl-4">
        <div className="flex items-center gap-3">
          {selecting && (
            <label className={`flex shrink-0 cursor-pointer ${coarseHitArea}`}>
              <input
                type="checkbox"
                aria-label={`Select ${name}`}
                checked={selected}
                disabled={selectionDisabled}
                onChange={onSelect}
                className="size-4 shrink-0 accent-primary"
              />
            </label>
          )}
          <UserAvatar userId={user.id} name={name} size="sm" />
          <div className="min-w-0">
            <div className="flex flex-wrap items-baseline gap-x-2">
              <Link
                to={`/users/${user.id}`}
                className="min-w-0 break-words font-semibold hover:underline"
                title={`Plex username: ${user.username}`}
              >
                {name}
              </Link>
              {name !== user.username && (
                <span className="break-all text-xs text-muted-foreground" title="Plex username">
                  {user.username}
                </span>
              )}
            </div>
            <div className="flex flex-wrap gap-x-3 text-xs text-muted-foreground empty:hidden">
              {user.user_type !== "shared" && <span>{USER_TYPE_LABEL[user.user_type] ?? user.user_type}</span>}
              <StateNote user={user} />
              <RestrictedNote user={user} />
              <DepartedBadge user={user} />
              <ColdStartBadge user={user} />
              <SharingUntouchedBadge user={user} />
              <PrivacyNote user={user} privacy={privacy} />
              <RequestNotes user={user} sources={requestSources} />
            </div>
          </div>
        </div>
      </TableCell>
      <TableCell className="text-sm tabular-nums max-lg:hidden lg:text-right">
        {user.history_depth.toLocaleString()}
      </TableCell>
      <TableCell className={`text-sm max-lg:!pl-10 ${metric}`}>
        <RowsCell user={user} collections={collections} />
      </TableCell>
      <TableCell className={`text-sm ${metric}`}>
        <PicksCell user={user} />
      </TableCell>
      <TableCell
        className="whitespace-nowrap text-sm max-lg:order-3 max-lg:text-xs max-lg:text-muted-foreground"
        title={user.last_run_at ? formatDate(user.last_run_at) : undefined}
      >
        {builtAt(user.last_run_at)}
      </TableCell>
      <TableCell className="flex items-center justify-end gap-2 whitespace-nowrap max-lg:order-2 lg:table-cell lg:pr-4 lg:text-right">
        <GatedSwitch
          checked={user.enabled && !blocked}
          reason={
            // Still switchable off: a departed person can be on after the sync refused a mass switch-off.
            user.departed && !user.enabled
              ? "No longer on this Plex server"
              : blocked
              ? `Plex's ${profileName(user)} restriction profile blocks Shortlist from hiding rows here. Clear it in Plex (Settings → Users & Sharing).`
              : undefined
          }
          onCheckedChange={onToggle}
          aria-label={`Shortlist row for ${name}`}
        />
        {/* Only for someone Plex no longer lists. On an active account this would read as "delete this
            user" — dropping their history while the nightly run carries on rebuilding their row. */}
        {user.departed && (
          <Button variant="ghost" size="sm" className="ml-2 text-destructive-text" onClick={onRemove}>
            Remove
          </Button>
        )}
      </TableCell>
      {/* Breaks the phone line between the switch and the figures. */}
      <td aria-hidden="true" className="!p-0 max-lg:order-2 max-lg:basis-full lg:hidden" />
    </TableRow>
  );
}

export function UsersPage() {
  const usersQuery = useUsers();
  const privacy = usePrivacyStatus();
  const collections = useCollections();
  const [search, setSearch] = useState("");
  const [status, setStatus] = useState<StatusFilter>("all");
  const [sort, setSort] = useState("name");
  // Bulk selection is a mode: the checkboxes and the bulk bar appear when the owner asks for them, so
  // the list itself reads as people rather than as a form.
  const [selecting, setSelecting] = useState(false);
  const [selected, setSelected] = useState<Set<number>>(new Set());
  const [batchBusy, setBatchBusy] = useState(false);
  const [allActionsOpen, setAllActionsOpen] = useState(false);
  const [batchError, setBatchError] = useState("");
  const users = usersQuery.data ?? [];
  const visibleUsers = users.filter((user) => {
    const matchesName = `${user.display_name} ${user.username}`.toLocaleLowerCase().includes(search.trim().toLocaleLowerCase());
    return matchesName && matchesStatus(user, status, privacy);
  }).sort((a, b) => sort === "history" ? b.history_depth - a.history_depth :
    sort === "last-run" ? (b.last_run_at ?? "").localeCompare(a.last_run_at ?? "") :
    byName(a, b));
  const navigate = useNavigate();
  const patchUser = usePatchUser();
  // Its own mutation, so a failed bulk pause is reported by the bulk message and nowhere else.
  const bulkPatch = usePatchUser();
  // Kept per person: a mutation only remembers its latest call, and two switches can be in flight.
  const [toggleFailures, setToggleFailures] = useState<ReadonlyMap<number, ToggleFailure>>(new Map());
  const onPage = useRef(true);
  useEffect(() => {
    onPage.current = true;
    return () => {
      onPage.current = false;
    };
  }, []);
  const setToggleFailure = (id: number, failure: ToggleFailure | null) =>
    setToggleFailures((before) => {
      const next = new Map(before);
      if (failure) next.set(id, failure);
      else next.delete(id);
      return next;
    });
  const toggleSelected = (id: number) =>
    setSelected((before) => {
      const next = new Set(before);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const selectedUsers = users.filter((user) => selected.has(user.id));
  const selectedVisible = visibleUsers.filter((user) => selected.has(user.id));
  const selectVisible = (on: boolean) =>
    setSelected((before) => {
      const next = new Set(before);
      for (const user of visibleUsers) {
        if (on) next.add(user.id);
        else next.delete(user.id);
      }
      return next;
    });
  const stopSelecting = () => {
    setSelecting(false);
    setSelected(new Set());
    setBatchError("");
  };
  const pauseSelected = async (paused: boolean) => {
    setBatchBusy(true);
    setBatchError("");
    const failed = new Set<number>();
    let queued = false;
    for (const user of selectedUsers) {
      try {
        const result = await bulkPatch.mutateAsync({ id: user.id, patch: { prefs: { paused } } });
        queued ||= result.queued;
      } catch {
        failed.add(user.id);
      }
    }
    setSelected(failed);
    setBatchBusy(false);
    if (failed.size) setBatchError(`${plural(failed.size, "person couldn’t", "people couldn’t")} be updated. They stay selected; try again. Other changes were saved.`);
    // users.py: pausing takes their rows off every surface NOW (`user.pause.hide`) and resuming
    // re-promotes them — it is not "rows stay exactly as they are".
    else if (queued)
      toast.success(
        paused
          ? `Paused. Their rows come off Home ${WHEN_PLEX_IS_FREE}; nothing is deleted.`
          : `Resumed for the people who are on. Their rows go back on Home ${WHEN_PLEX_IS_FREE}.`,
      );
    else toast.success(paused ? "Paused. Their rows are off Home until you resume; nothing is deleted." : "Resumed for the people who are on. Their rows go back on Home.");
  };
  // ONCE for the page, never per row — see RequestsCell.
  const requestSources = useRequestRowSources("", true);

  /**
   * Toggle one person, and say so immediately.
   *
   * Turning someone OFF removes their rows from Plex and re-merges every account's share filter
   * before the request returns — seconds of real work on a shared server. Waiting for the response
   * to give feedback made the click look ignored, and the only thing that eventually appeared was a
   * generic job toast ("Remove a disabled person's rows") that named the machinery rather than the
   * decision. This names the person and the consequence, up front, and resolves in place.
   */
  const toggleUser = async (user: User, enabled: boolean) => {
    const who = personName(user);
    const id = `user-toggle-${user.id}`;
    setToggleFailure(user.id, null);
    toast.loading(enabled ? `Turning on ${who}…` : `Turning off ${who}…`, {
      id,
      description: enabled
        ? "They get a row on the next run. Restoring their access to the shared rows now."
        : "Removing their rows from Plex and updating everyone's share filters.",
    });
    // Awaited, not mutate() callbacks: those run only for the latest call of a still-mounted page, which
    // left an earlier person's loading toast up for good.
    let queued: boolean;
    try {
      ({ queued } = await patchUser.mutateAsync({ id: user.id, patch: { enabled } }));
    } catch (error) {
      if (onPage.current) {
        // The alert on the page stays; a toast would repeat it and then vanish.
        toast.dismiss(id);
        setToggleFailure(user.id, { user, enabled, error });
      } else {
        toast.error(`Couldn’t turn ${enabled ? "on" : "off"} ${who}`, {
          id,
          description: apiErrorMessage(error, "The change was not saved."),
        });
      }
      return;
    }
    toast.success(enabled ? `${who} is on` : `${who} is off`, {
      id,
      description: enabled
        ? "Their row is rebuilt on the next run."
        : queued
          ? `Their rows come off Plex ${WHEN_PLEX_IS_FREE}.`
          : "Their rows are off Plex and everyone else's filters are updated.",
      action: {
        label: "Jobs",
        onClick: () => navigate("/activity?tab=jobs"),
      },
    });
  };
  const setAll = useSetAllUsersEnabled();
  const queryClient = useQueryClient();
  const [confirmDisableOpen, setConfirmDisableOpen] = useState(false);
  const [confirmEnableOpen, setConfirmEnableOpen] = useState(false);
  // Who the owner is about to file away. Confirmed rather than one-click: it drops their pick history
  // and run history, and that is not something to undo by clicking again.
  const [removing, setRemoving] = useState<User | null>(null);
  const removeUser = useRemoveUser();
  // Shown in the confirm dialog while one is open: on the page it would sit behind the dialog's overlay.
  const setAllAlert = setAll.isError && (
    <MutationAlert
      className="mb-4"
      error={setAll.error}
      fallback="Couldn’t update everyone at once. Try again."
    />
  );
  const confirmSetAll = (enabled: boolean) => {
    setAllActionsOpen(false);
    // So an earlier attempt's error doesn't greet this one.
    setAll.reset();
    (enabled ? setConfirmEnableOpen : setConfirmDisableOpen)(true);
  };

  // "Add people" is the roster sync: Shortlist finds people through Plex, so adding someone means
  // sharing the server with them in Plex and pulling the roster again. The wizard syncs on its way
  // past, but an install that finished setup had NO other way to pull it — so someone newly invited
  // to Plex, and the owner's own row, never appeared.
  const sync = useMutation({
    mutationFn: api.syncUsers,
    // A sync is a Plex WRITER (it renames collections when a nickname changes), so it waits for a
    // run to finish rather than writing underneath it. Without this the button would just stop
    // spinning and nothing would visibly change — the roster is unchanged because it has not run yet.
    onSuccess: (result) =>
      result.queued
        ? toast.success("Sync queued", {
            description: SYNC_QUEUED_REASON,
          })
        : result.added || result.updated
          ? toast.success(`Synced: ${result.added} new, ${result.updated} updated`)
          : toast.success("Synced: no changes", {
              description:
                "Nobody new on plex.tv. Share the server with them in Plex, then try again.",
            }),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: queryKeys.users }),
  });
  const hasOwner = users.some((user) => user.user_type === "owner");

  return (
    <div>
      <PageHeader
        title="Users"
        subtitle="Turn rows on or off for each person and see what they can see."
        actions={
          <>
            {/* Neither the trigger nor its items carry `loading` — they merely OPEN a confirmation; the
                mutation (and its loading state) belongs to the confirm button inside it. */}
            <HeaderPopover
              open={allActionsOpen}
              onOpenChange={setAllActionsOpen}
              align="right"
              label="All user actions"
              width={192}
              className="grid p-1"
              trigger={<Button variant="outline">All users…</Button>}
            >
              <Button variant="ghost" className="justify-start" onClick={() => confirmSetAll(true)}>Enable all</Button>
              <Button variant="ghost" className="justify-start" onClick={() => confirmSetAll(false)}>Disable all</Button>
            </HeaderPopover>
            <Button
              onClick={() => sync.mutate()}
              loading={sync.isPending}
              title="Add people from plex.tv"
            >
              <UserPlus aria-hidden="true" />
              Add people
            </Button>
          </>
        }
      />

      {sync.isError && (
        <MutationAlert
          className="mb-4"
          error={sync.error}
          fallback="Couldn’t reach plex.tv to refresh the user list. Try again."
          onRetry={() => sync.mutate()}
        />
      )}

      {/* The Switch reads the server's answer, so a rejected PATCH just snaps it back — which is
          indistinguishable from the click never landing unless we say what happened. */}
      {[...toggleFailures.values()].map(({ user, enabled, error }) => (
        <MutationAlert
          key={user.id}
          className="mb-4"
          lead={`Couldn’t turn ${enabled ? "on" : "off"} ${personName(user)}.`}
          error={error}
          fallback="The change was not saved."
          onRetry={() => void toggleUser(user, enabled)}
        />
      ))}
      {!confirmEnableOpen && !confirmDisableOpen && setAllAlert}

      <Dialog
        open={removing !== null}
        onOpenChange={(open) => !open && setRemoving(null)}
      >
        <DialogContent>
          <DialogHeader>
            <DialogTitle>
              Remove {removing && personName(removing)}?
            </DialogTitle>
            <DialogDescription>
              Deletes their pick and run history, watch history and row settings, and lowers your dashboard totals. Keeps their account, the shared rows you chose them for, and the copy of their share settings that uninstall needs.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setRemoving(null)}>
              Keep them
            </Button>
            <Button
              variant="destructive"
              disabled={removeUser.isPending}
              onClick={() => {
                const target = removing;
                if (!target) return;
                removeUser.mutate(target.id, {
                  onSuccess: (result) => {
                    toast.success(
                      `${personName(target)} removed. ${plural(result.picks_deleted, "pick")} and ${plural(result.runs_deleted, "run")} deleted.`,
                    );
                    setRemoving(null);
                  },
                  onError: (e) => toast.error(apiErrorMessage(e, "Couldn’t remove them. Try again.")),
                });
              }}
            >
              Remove
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <Dialog open={confirmEnableOpen} onOpenChange={setConfirmEnableOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Turn on every user?</DialogTitle>
            {/* Don't promise everyone a row: an account with a Plex restriction profile is skipped (Plex
                refuses the privacy filter for it), and a person still needs to be in a row's audience. */}
            <DialogDescription>
              Turns on every user. Accounts with a Plex restriction profile are skipped. Rows build at the next run.
            </DialogDescription>
          </DialogHeader>
          {setAllAlert}
          <DialogFooter>
            <Button variant="ghost" onClick={() => setConfirmEnableOpen(false)}>
              Cancel
            </Button>
            <Button
              loading={setAll.isPending && setAll.variables === true}
              onClick={() =>
                setAll.mutate(true, {
                  onSuccess: () => setConfirmEnableOpen(false),
                })
              }
            >
              Enable all
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <Dialog open={confirmDisableOpen} onOpenChange={setConfirmDisableOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Turn off every user?</DialogTitle>
            {/* NOT "share filters are left untouched" — turning someone off queues a privacy pass
                that WRITES their share filter (users.py `remove_users_rows` → `queue_privacy_sync`),
                which is what stops a disabled account seeing the shared rows too. */}
            <DialogDescription>
              Removes every Shortlist row from Plex now and updates share filters to match. Your original sharing settings stay saved for uninstall. Turning a person back on rebuilds their row.
            </DialogDescription>
          </DialogHeader>
          {setAllAlert}
          <DialogFooter>
            <Button
              variant="ghost"
              onClick={() => setConfirmDisableOpen(false)}
            >
              Cancel
            </Button>
            <Button
              variant="destructive"
              loading={setAll.isPending && setAll.variables === false}
              onClick={() =>
                setAll.mutate(false, {
                  onSuccess: ({ queued }) => {
                    setConfirmDisableOpen(false);
                    if (queued)
                      toast.success("Everyone is off", {
                        description: `Their rows come off Plex ${WHEN_PLEX_IS_FREE}.`,
                      });
                  },
                })
              }
            >
              Disable all
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Outside the list's read: the setting applies with nobody on the list too. */}
      <AutoEnableCard />

      <QueryBoundary
        query={usersQuery}
        skeleton={<UsersSkeleton />}
        isEmpty={(list) => list.length === 0}
        empty={
          <EmptyState
            title="No users yet"
            hint="Press Add people. If that finds nobody, check the Plex connection in Settings → Connections."
          />
        }
      >
        {(list) => (
          <div className="space-y-4">
            {hasOwner && <OwnerNote />}
            <ReadNotes privacy={privacy} collections={collections} requestSources={requestSources} />
            {/* Once for the page: per person it was the same dash forty times over. */}
            {requestSources.data && !requestSources.isError && noRequestSource(requestSources.data) && (
              <p className="flex items-start gap-2 text-sm text-muted-foreground">
                <Info aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
                <span>
                  No request source is connected, so nobody&rsquo;s missing picks can be requested.{" "}
                  <Link to="/settings/connections" className="underline underline-offset-4 hover:text-foreground">
                    Set one up in Connections
                  </Link>
                </span>
              </p>
            )}
            <div className="relative flex flex-wrap items-center gap-x-3 gap-y-2 pt-4">
            <LoadingNote privacy={privacy.isPending} sources={requestSources.isPending} />
            <div role="group" aria-label="Filter and sort users" className="flex min-w-0 max-w-full flex-wrap items-center gap-3">
              <div className="relative w-full sm:w-44" role="search" aria-label="Find a user">
                <Search aria-hidden="true" className="absolute left-3 top-2.5 size-4 text-faint-foreground" />
                <Input type="search" aria-label="Search users" placeholder="Find a person…" value={search} onChange={(event) => setSearch(event.target.value)} className="pl-9" />
              </div>
              <Segmented<StatusFilter>
                joined
                ariaLabel="Show"
                value={status}
                onChange={setStatus}
                options={STATUS_FILTERS.map(({ value, label }) => ({
                  value,
                  label: (
                    <>
                      {label}
                      <span className="ml-1.5 tabular-nums opacity-70">{users.filter((user) => matchesStatus(user, value, privacy)).length}</span>
                    </>
                  ),
                }))}
              />
              <div className="relative">
                <ArrowUpDown aria-hidden="true" className="pointer-events-none absolute left-2.5 top-1/2 size-3.5 -translate-y-1/2 text-muted-foreground" />
                <Select
                  aria-label="Sort users"
                  value={sort}
                  onChange={(event) => setSort(event.target.value)}
                  className="w-auto pl-8 pr-2"
                >
                  <option value="name">Name A-Z</option>
                  <option value="history">Most watch history</option>
                  <option value="last-run">Last run</option>
                </Select>
              </div>
            </div>
            <div role="group" aria-label="User list controls" className="ml-auto flex flex-wrap items-center gap-x-3 gap-y-2 text-xs text-muted-foreground">
              {/* One width for both labels, and nothing else in this group changes: a wider group drops below the filters. */}
              <Button
                size="sm"
                variant="outline"
                className="w-28"
                disabled={batchBusy}
                onClick={selecting ? stopSelecting : () => setSelecting(true)}
                title={selecting ? undefined : "Pick people to pause or resume together"}
              >
                {selecting ? "Done selecting" : "Select people"}
              </Button>
              {/* Beside the people it is about, not in a Settings section: "is everyone's row actually
                  hidden from everyone else" is a question the owner asks while looking at this list. */}
              <Button size="sm" variant="ghost" asChild>
                <Link to="/privacy">
                  <ShieldCheck aria-hidden="true" />
                  Privacy
                </Link>
              </Button>
              {/* Always here, not only on the owner note: that note is dismissible, and dismissing "you see
                  everyone's rows" must not hide the only way back to this tool. */}
              {hasOwner && (
                <Button size="sm" variant="ghost" asChild>
                  <Link to="/watching-account?setup=1">
                    <Eye aria-hidden="true" />
                    Watching account
                  </Link>
                </Button>
              )}
            </div>
            </div>
            {selecting && (
              <BulkBar
                count={selectedUsers.length}
                visible={visibleUsers.length}
                selectedVisible={selectedVisible.length}
                busy={batchBusy}
                onSelectVisible={selectVisible}
                onClear={() => setSelected(new Set())}
                onPause={(paused) => void pauseSelected(paused)}
              />
            )}
            {batchError && <p role="alert" className="text-sm text-destructive-text">{batchError}</p>}
            {visibleUsers.length === 0 ? (
              <EmptyState title="No matching users" hint="Try another name or status." action={<Button variant="outline" onClick={() => { setSearch(""); setStatus("all"); }}>Clear filters</Button>} />
            ) : (
              <div className="overflow-hidden rounded-xl border bg-card">
                <Table>
                  <TableHeader className="hidden lg:table-header-group">
                    <TableRow className="hover:bg-transparent">
                      <TableHead className="pl-4">Person</TableHead>
                      <TableHead className="text-right">Titles watched</TableHead>
                      <TableHead className="text-right">Rows</TableHead>
                      <TableHead className="text-right">
                        Picks watched
                        <span className="block text-xs font-normal text-faint-foreground">30 days</span>
                      </TableHead>
                      <TableHead>Last run</TableHead>
                      <TableHead className="pr-4 text-right">
                        <span className="sr-only">Shortlist row on or off</span>
                      </TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody className="block divide-y lg:table-row-group">
                    {visibleUsers.map((user) => (
                      <PersonRow
                        key={user.id}
                        user={user}
                        selecting={selecting}
                        selected={selected.has(user.id)}
                        selectionDisabled={batchBusy}
                        onSelect={() => toggleSelected(user.id)}
                        onToggle={(enabled) => void toggleUser(user, enabled)}
                        onRemove={() => setRemoving(user)}
                        collections={collections}
                        privacy={privacy}
                        requestSources={requestSources}
                      />
                    ))}
                  </TableBody>
                </Table>
              </div>
            )}
            <p role="status" className={visibleUsers.length === list.length ? "sr-only" : "text-xs text-muted-foreground"}>
              Showing {visibleUsers.length} of {people(list.length)}
            </p>
          </div>
        )}
      </QueryBoundary>
    </div>
  );
}
