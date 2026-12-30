import { Inbox } from "lucide-react";
import { useId } from "react";

import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { useSeerrOptions } from "@/lib/queries";

/** What picking this account will DO, in the dropdown itself.
 *
 *  The difference between "filed for you to look at" and "already downloading" is the single most
 *  consequential thing on this screen, and it is a property of the ACCOUNT, not of anything Shortlist
 *  sends. Leaving it to be discovered from where the titles ended up is how someone finds out the
 *  hard way. Partial is real and worth naming: an account can auto-approve films but not shows. */
function accountEffect(u: {
  auto_approve_movies?: boolean;
  auto_approve_tv?: boolean;
}): string {
  const films = u.auto_approve_movies ?? false;
  const shows = u.auto_approve_tv ?? false;
  if (films && shows) return "approves automatically";
  if (!films && !shows) return "requests wait for approval";
  return films
    ? "films approve automatically, shows wait"
    : "shows approve automatically, films wait";
}

/** Where requests go when Overseerr/Jellyseerr is the target. Deliberately much smaller than
 *  `ArrCard`: quality profile, root folder and 4K routing are the *seerr's own rules, which is the
 *  whole reason to route through it. The only choice left is whose name the request goes out under. */
export function OverseerrCard({
  userId,
  onUserChange,
}: {
  userId: number;
  onUserChange: (next: number) => void;
}) {
  const options = useSeerrOptions(true);
  const userSelectId = useId();
  // Undefined while the list is still loading as well as when it genuinely lacks the account —
  // both mean "cannot name it yet", which is exactly when the fallback option below is needed.
  const defaultAccount = options.data?.users.find(
    (u) => u.id === options.data?.default_user_id,
  );
  // Resolve 0 ("Server default") to the account the API key actually is, the same way the panel
  // does. Looking up the raw 0 finds nothing, so everything keyed on `chosen` silently vanished on
  // the one setting almost everybody leaves alone.
  const chosen =
    options.data?.users.find(
      (u) => u.id === (userId || options.data?.default_user_id),
    ) ?? undefined;
  const others = (options.data?.users ?? []).filter(
    (u) => u.id !== options.data?.default_user_id,
  );
  const serviceAccounts = others.filter((u) => !u.is_plex_user);
  const people = others.filter((u) => u.is_plex_user);
  // An account already able to hold requests for review, if there is one.
  const holdingAccount = serviceAccounts.find(
    (u) => !u.auto_approve_movies && !u.auto_approve_tv,
  );

  return (
    <div className="space-y-4">
      <div className="space-y-1">
        <p className="flex items-center gap-2 font-medium">
          <Inbox aria-hidden="true" className="h-4 w-4 text-muted-foreground" />
          Overseerr / Jellyseerr
        </p>
        <p className="text-sm text-muted-foreground">
          Files a request for films and shows. It decides the quality, folder
          and approval. Overseerr, Jellyseerr and Seerr all work.
        </p>
      </div>

      <div className="space-y-2">
        {/* Label and control on one line. A single short choice in a full-width box reads as an
            empty text field waiting to be typed into — the two Arr cards get away with w-full
            because they sit two-up in a grid, and this one does not. Stacks under `sm`. */}
        <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
          <Label htmlFor={userSelectId} className="shrink-0">
            Request as
          </Label>
          {/* The error is shown ABOVE the control, never instead of it. An unreachable Overseerr
            cannot name its accounts, but the choice already saved is still the owner's to see
            and to undo — hiding the select left someone whose instance was briefly down unable
            to put it back to Server default. */}
          {options.isError && (
            <p className="text-sm text-destructive-text">
              Couldn&rsquo;t reach Overseerr to load its accounts. Check its
              address and API key on the Overseerr / Jellyseerr card in Connections, and
              press Test there. You can still change this back to the server
              default in the meantime.
            </p>
          )}
          <Select
            id={userSelectId}
            className="sm:w-auto sm:min-w-[24rem]"
            disabled={options.isPending}
            value={userId}
            onChange={(e) => onUserChange(Number(e.target.value))}
          >
            {/* The default carries its effect too, and it is the one that matters most — it is
              what nearly everyone will leave selected. `default_user_id` is what makes it
              nameable at all; without it this said "whoever owns the API key", which is a
              shrug where the consequence should be. */}
            <option value={0}>
              {options.isPending
                ? "Loading…"
                : defaultAccount
                  ? `Server default (${defaultAccount.name}): ${accountEffect(defaultAccount)}`
                  : "Server default (whoever owns the API key)"}
            </option>
            {/* Accounts made for this first, then real people. People ARE offered: on most
                instances every account that does not auto-approve belongs to one, so hiding
                them left owners with nothing to pick and every title downloading immediately.
                An option that can be misused but has a real use gets a warning, not a ban —
                the note under the picker says what choosing a person costs them. */}
            {serviceAccounts.length > 0 && (
              <optgroup label="Accounts made for this">
                {serviceAccounts.map((u) => (
                  <option key={u.id} value={u.id}>
                    {u.name}: {accountEffect(u)}
                  </option>
                ))}
              </optgroup>
            )}
            {people.length > 0 && (
              <optgroup label="People on your server">
                {people.map((u) => (
                  <option key={u.id} value={u.id}>
                    {u.name}: {accountEffect(u)}
                  </option>
                ))}
              </optgroup>
            )}
            {/* A saved account the list does not contain — because the fetch failed, or because
              it was since deleted in Overseerr. Without it the select falls back to its first
              option and the screen silently misreports the saved value as "Server default",
              which the next autosave would then WRITE. Keyed on the LIST, not on isError, so
              the deleted-account case is covered by the same three lines. */}
            {userId !== 0 && !chosen && (
              <option value={userId}>Account #{userId}</option>
            )}
          </Select>
        </div>
        {/* Only the ACTION. The dropdown above already states whether this account approves,
            and the summary below states what that means for a title — saying it a third time
            here meant hedging ("usually an admin, so they'll be approved") what the dropdown
            states as fact, and promising "go straight to Radarr/Sonarr", which is Overseerr's
            own setup to decide, not ours. An account that already holds requests needs no line
            at all: the other two have said it. */}
        {chosen &&
          (chosen.auto_approve_movies || chosen.auto_approve_tv) && (
            <p className="text-sm text-muted-foreground">
              Want to check them in Overseerr first?{" "}
              {holdingAccount ? (
                <>
                  Pick{" "}
                  <strong className="font-medium text-foreground">
                    {holdingAccount.name}
                  </strong>{" "}
                  above.
                </>
              ) : (
                <>
                  Make a user there without auto-approve, and pick it here.
                </>
              )}
            </p>
          )}
        {/* Only when a real person is actually chosen. A title here is usually wanted by
            several people at once while an Overseerr request has one requester, so this is a
            real cost — but it is the owner's server and their call, so it is stated at the
            moment they make it rather than used to remove the option. */}
        {chosen?.is_plex_user && (
          <p className="text-sm text-muted-foreground">
            Every request will show as{" "}
            <strong className="font-medium text-foreground">
              {chosen.name}
            </strong>
            &rsquo;s, count against their quota and notify them, including
            titles they had nothing to do with. A local account in Overseerr
            avoids that.
          </p>
        )}
      </div>
    </div>
  );
}
