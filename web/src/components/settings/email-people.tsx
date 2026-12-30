import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { SavedIndicator } from "@/components/saved-indicator";
import { Input } from "@/components/ui/input";
import { UserAvatar } from "@/components/user-avatar";
import { cannotGet, wantsEmail } from "@/lib/email-audience";
import { queryKeys, usePatchUser } from "@/lib/queries";
import type { EmailStatus } from "@/lib/types";

/** Above this many people the list gets a filter box. */
const FILTER_ABOVE = 10;

type Person = EmailStatus["people"][number];

/** Everybody, one tick each, with a filter once they are many. Somebody `why` names a reason for has no tick. */
export function PeopleTicks({
  status,
  checked,
  note,
  onChange,
  why = (person) => cannotGet(person, status.addresses_read),
}: {
  status: EmailStatus;
  checked: (person: Person) => boolean;
  note: (person: Person) => string | null;
  onChange: (person: Person, on: boolean) => void;
  why?: (person: Person) => string | null;
}) {
  const [filter, setFilter] = useState("");
  const wanted = filter.trim().toLowerCase();
  const shown = status.people.filter((person) => person.name.toLowerCase().includes(wanted));
  return (
    <>
      {status.people.length > FILTER_ABOVE && (
        <Input
          type="search"
          aria-label="Filter people"
          placeholder="Filter people"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
        />
      )}
      {shown.length > 0 && (
        <ul aria-label="People" className="max-h-72 overflow-y-auto rounded-md border p-1">
          {shown.map((person) => {
            const reason = why(person);
            const face = <UserAvatar userId={person.user_id} name={person.name} size="sm" />;
            return (
              <li key={person.user_id}>
                {reason ? (
                  <div className="flex min-h-11 items-center gap-2.5 px-2 py-1.5 text-sm">
                    <span className="h-4 w-4 shrink-0" />
                    {face}
                    {/* The reason drops under a name too long to share its line. */}
                    <span className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-x-3">
                      <span className="min-w-0 break-words">{person.name}</span>
                      {person.restricted || person.address ? (
                        <span className="text-xs text-muted-foreground">{reason}</span>
                      ) : (
                        <Link to={`/users/${person.user_id}`} className="text-xs underline underline-offset-4">
                          {reason}
                        </Link>
                      )}
                    </span>
                  </div>
                ) : (
                  <label className="flex min-h-11 cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 text-sm transition-colors hover:bg-muted/50">
                    <input
                      type="checkbox"
                      className="h-4 w-4 shrink-0 accent-primary"
                      checked={checked(person)}
                      onChange={(event) => onChange(person, event.target.checked)}
                    />
                    {face}
                    <span className="flex min-w-0 flex-1 flex-wrap items-center justify-between gap-x-3">
                      <span className="min-w-0 break-words">{person.name}</span>
                      <span className="text-xs text-muted-foreground">{note(person)}</span>
                    </span>
                  </label>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </>
  );
}

/** Who gets the email: one tick each, saved as soon as it is pressed. */
export function EmailPeople({ status, audience }: { status: EmailStatus; audience: "chosen" | "everyone" }) {
  const patchUser = usePatchUser();
  const queryClient = useQueryClient();
  const [saved, setSaved] = useState(false);
  const [failed, setFailed] = useState<{ error: unknown; id: number; on: boolean } | null>(null);

  // Written into the status we hold: reading it again would ask plex.tv for every address on each tick.
  const show = (id: number, chosen: boolean | null) =>
    queryClient.setQueryData<EmailStatus>(queryKeys.email, (old) =>
      old
        ? { ...old, people: old.people.map((person) => (person.user_id === id ? { ...person, chosen } : person)) }
        : old,
    );

  const save = async (id: number, on: boolean) => {
    const before = status.people.find((person) => person.user_id === id)?.chosen ?? null;
    setSaved(false);
    setFailed(null);
    await queryClient.cancelQueries({ queryKey: queryKeys.email, exact: true });
    show(id, on);
    try {
      await patchUser.mutateAsync({ id, patch: { email_picks: on } });
      setSaved(true);
    } catch (error) {
      show(id, before);
      setFailed({ error, id, on });
    }
  };

  const nobody = !status.people.some(
    (person) => !cannotGet(person, status.addresses_read) && wantsEmail(audience, person.chosen),
  );
  const chosen = status.people.filter((person) => person.chosen === true).length;

  return (
    <div className="space-y-2">
      {!status.addresses_read && (
        <p className="text-sm text-warning">Couldn’t read email addresses from plex.tv just now. Reload the page to try again.</p>
      )}
      <PeopleTicks
        status={status}
        checked={(person) => wantsEmail(audience, person.chosen)}
        note={(person) => (person.stopped && person.chosen === false ? "Stopped it themselves" : person.address)}
        onChange={(person, on) => void save(person.user_id, on)}
      />
      <div className="flex flex-wrap items-center gap-x-2">
        {nobody ? (
          <p className="text-sm text-muted-foreground">Nobody is chosen yet, so nobody gets it.</p>
        ) : (
          audience === "chosen" && (
            <p className="text-sm text-muted-foreground">
              {chosen} {chosen === 1 ? "person" : "people"} chosen. Each email goes to their Plex address, or the one you type on their page.
            </p>
          )
        )}
        <SavedIndicator show={saved} />
      </div>
      {failed && (
        <MutationAlert
          error={failed.error}
          fallback="Couldn’t save. Nothing changed."
          onRetry={() => void save(failed.id, failed.on)}
        />
      )}
    </div>
  );
}
