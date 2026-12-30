import { Eye } from "lucide-react";
import { Link } from "react-router";

import { audienceUsers } from "@/components/rows/row-facts";
import { PeopleBrowser } from "@/components/rows/people-browser";
import { Switch } from "@/components/ui/switch";
import { UserAvatar } from "@/components/user-avatar";
import { accountSummary } from "@/lib/privacy/privacy-grid";
import { knownState } from "@/lib/privacy/privacy-states";
import type { AccountPrivacy, CollectionInput, PlexLibrary, PrivacyStatus, User } from "@/lib/types";
import { cn } from "@/lib/utils";
import { personName } from "@/lib/people/user-names";
import { profileBlocksRows } from "@/lib/people/user-state";
import { USER_TYPE_LABEL } from "@/lib/people/user-profile";

type HidesAnswer = { text: string; tone: "ok" | "warn" | "muted"; link?: boolean };

/**
 * "Their account hides other rows", in the words of the Privacy page's own states
 * (`api/privacy.py::_account`). It REPORTS what plex.tv said when the privacy endpoint last read it;
 * nothing here judges or changes it.
 */
function hidesAnswer(
  account: AccountPrivacy | undefined,
  privacy: "loading" | "error" | "ready",
  status: PrivacyStatus | undefined,
): HidesAnswer {
  if (privacy === "loading") return { text: "Checking…", tone: "muted" };
  if (privacy === "error" || !account) return { text: "Not checked", tone: "muted" };
  switch (knownState(account.state)) {
    case "hiding":
      // Stored is not applied: a run can see Plex showing rows the filter excludes.
      return status && accountSummary(account, status).stored_not_applied > 0
        ? { text: "No: rules stored, not applied", tone: "warn", link: true }
        : { text: "Yes", tone: "ok" };
    case "missing":
      return { text: "No: share filter missing", tone: "warn", link: true };
    case "unreadable_filter":
      return { text: "No: Plex can't read its share filter", tone: "warn", link: true };
    case "refused_by_plex":
      // The server reports this state only for an account with a restriction profile.
      return { text: `No: ${account.restriction_profile} restriction profile`, tone: "warn", link: true };
    case "left_alone":
      return { text: "No: left alone by choice", tone: "muted" };
    case "owner":
    case "unknown":
      return { text: "Not checked", tone: "muted" };
  }
}

function Hides({ answer }: { answer: HidesAnswer }) {
  if (answer.link) {
    return (
      <Link
        to="/privacy"
        className="inline-flex items-center gap-1.5 rounded-sm text-warning underline-offset-2 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <span aria-hidden="true" className="size-1.5 shrink-0 rounded-full bg-warning" />
        {answer.text} →
      </Link>
    );
  }
  return (
    <span className={cn(answer.tone === "muted" && "text-muted-foreground")}>{answer.text}</span>
  );
}

/**
 * Who the row reaches, one line per person: where they get a copy, and whether their account keeps
 * everyone else's rows off their Home. The owner can't see as these people,
 * so this is the closest the editor gets to "what will Sarah see".
 */
export function RowAudienceTable({
  input,
  users,
  libraries,
  accounts,
  privacy,
  status,
  onSelect,
}: {
  input: Pick<CollectionInput, "audience" | "audience_user_ids"> & Partial<Pick<CollectionInput, "trailer_row">>;
  users: User[];
  /** The libraries this row lands in, already resolved from its picker. */
  libraries: PlexLibrary[] | null;
  accounts: AccountPrivacy[];
  privacy: "loading" | "error" | "ready";
  /** The whole reading, which says whether Plex is applying what `accounts` stores. */
  status?: PrivacyStatus;
  /** In Choose people, selection shares this table instead of adding a second roster. */
  onSelect?: (id: number, checked: boolean) => void;
}) {
  // The owner is the line under the table, not a row in it: Plex can't restrict them, so "does
  // their account hide other rows" has only one answer, and it is the caveat itself.
  const reached = audienceUsers(input, users);
  const choosing = input.audience === "subset" && onSelect !== undefined;
  const people = choosing ? users : reached.filter((user) => user.user_type !== "owner");
  // Shortlist doesn't know which libraries each share opens, only which ones the row lands in, so
  // every line names the same libraries and the note under the table says what decides the rest.
  const where = input.trailer_row
    ? "The libraries with clips"
    : libraries === null
      ? "Every library of its type"
      : libraries.length === 0
        ? "No library yet"
        : libraries.map((library) => library.title).join(", ");

  return (
    <div className="space-y-3">
      <PeopleBrowser users={people} empty={
        <p className={cn("text-sm", reached.length === 0 ? "text-warning" : "text-muted-foreground")}>
          {users.length === 0
            ? "No users yet. Press Add people on the Users page."
            : reached.length === 0
            ? "Nobody enabled is in this audience."
            : "Only you get this row: no one else enabled is in its audience."}
        </p>
      }>{(visible) => (
        <div className="min-w-0 overflow-hidden rounded-md border">
          <table aria-label="People" className="w-full table-fixed text-sm">
            <thead className="hidden border-b bg-elevated text-left text-xs text-muted-foreground sm:table-header-group">
              <tr>
                <th scope="col" className="px-3 py-2 font-medium">
                  Person
                </th>
                <th scope="col" className="hidden px-3 py-2 font-medium sm:table-cell sm:w-[30%]">
                  Gets a copy in
                </th>
                <th scope="col" className="w-[40%] px-3 py-2 font-medium sm:w-[28%]">
                  <span className="sm:hidden">Hides other rows</span>
                  <span className="hidden sm:inline">Their account hides other rows</span>
                </th>
              </tr>
            </thead>
            <tbody className="block divide-y sm:table-row-group">
              {visible.map((user) => {
                const name = personName(user);
                // No run builds for an account whose profile blocks rows, and the trailer job offers any account with
                // a profile nothing (`trailers/choose.py`).
                const blocked = profileBlocksRows(user) || (input.trailer_row && user.restriction_profile);
                const copy = !user.enabled ? "Shortlist disabled" : user.prefs?.paused ? "Paused" : blocked ? "Doesn't get this row" : choosing && !input.audience_user_ids.includes(user.id) ? "Not selected" : where;
                return (
                  <tr key={user.id} className="grid grid-cols-2 gap-3 p-3 sm:table-row sm:p-0">
                    <td className="col-span-2 min-w-0 align-middle sm:px-3 sm:py-2.5">
                      <div className="flex min-w-0 items-center gap-2">
                        {choosing && <Switch checked={input.audience_user_ids.includes(user.id)} onCheckedChange={(checked) => onSelect(user.id, checked)} aria-label={name} />}
                        <UserAvatar userId={user.id} name={name} size="sm" />
                        <div className="min-w-0">
                          <p className="break-words font-medium sm:truncate" title={name}>
                            {name} <span className="text-xs font-normal text-muted-foreground">{USER_TYPE_LABEL[user.user_type] ?? user.user_type}</span>
                          </p>
                        </div>
                      </div>
                    </td>
                    <td className="min-w-0 break-words align-middle text-xs sm:px-3 sm:py-2.5 sm:text-sm">
                      <span className="mb-1 block text-xs text-muted-foreground sm:hidden">Gets a copy in</span>
                      {copy}
                    </td>
                    <td className="min-w-0 break-words align-middle text-xs sm:px-3 sm:py-2.5 sm:text-sm">
                      <span className="mb-1 block text-xs text-muted-foreground sm:hidden">Hides other rows</span>
                      {user.user_type === "owner" ? <span className="text-muted-foreground">Owner (cannot be restricted)</span> : <Hides
                        answer={hidesAnswer(
                          accounts.find((account) => account.user_id === user.id),
                          privacy,
                          status,
                        )}
                      />}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}</PeopleBrowser>
      <p className="text-xs text-muted-foreground">
        A person only sees the row in libraries their share opens.
        {privacy === "error" && " Couldn't read each account's share filter from plex.tv just now."}
      </p>
      <p className="flex items-start gap-2 text-sm text-muted-foreground">
        <Eye aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
        You see every person&rsquo;s row. Plex can&rsquo;t restrict the owner,
        so your view isn&rsquo;t what they see.
      </p>
    </div>
  );
}
