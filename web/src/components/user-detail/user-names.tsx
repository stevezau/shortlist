import { Link } from "react-router";

import { NameOrder } from "@/components/name-order";
import { BlurSaveField } from "@/components/user-detail/blur-save-field";
import { useSettings } from "@/lib/queries";
import type { User } from "@/lib/types";

const RENAMES = " Saving renames the rows on Plex that show it.";

/**
 * What this person is called: by the owner, on their rows and in their emails. Neither field touches their slug,
 * so their row's label, and the share filters that hide it from everyone else, are unaffected.
 */
export function UserNames({ user }: { user: User }) {
  const settings = useSettings();
  const rowsShortlist = settings.data?.["row.user_name"] !== "username";
  const privateNickname = !rowsShortlist && settings.data?.["email.user_name"] !== "shortlist";
  const places = [
    ["You see", user.called.screens],
    ["On their rows", user.called.rows],
    ["In their emails", user.called.emails],
  ] as const;

  return (
    <div className="space-y-3">
      <div className="grid gap-4 lg:grid-cols-2">
        <BlurSaveField
          user={user}
          field="nickname"
          id="user-nickname"
          label="Nickname"
          placeholder={user.friendly_name || user.username}
          maxLength={255}
          errorText="Couldn’t save this nickname. Try again."
          help={
            privateNickname
              ? "Only you see this."
              : `People see it too where Name in Shortlist is chosen.${rowsShortlist ? RENAMES : ""}`
          }
        />
        <BlurSaveField
          user={user}
          field="shown_name"
          id="user-shown-name"
          label="Name they see"
          placeholder={user.called.rows.name}
          maxLength={60}
          errorText="Couldn’t save. Nothing changed."
          help={`On their rows and in emails, whatever else is set. Leave empty to use the order below.${RENAMES}`}
        />
      </div>
      <dl className="space-y-2 text-sm">
        {places.map(([where, called]) => (
          <div key={where} className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <dt className="w-32 shrink-0 text-muted-foreground">{where}</dt>
            <dd className="min-w-0 font-medium [overflow-wrap:anywhere]">{called.name}</dd>
            <dd>
              <NameOrder order={called.order} source={called.source} />
            </dd>
          </div>
        ))}
      </dl>
      <p className="text-sm text-muted-foreground">
        The first one that’s filled in is used.{" "}
        <Link to="/settings/defaults#names" className="underline underline-offset-4">
          Change it for everyone
        </Link>
      </p>
    </div>
  );
}
