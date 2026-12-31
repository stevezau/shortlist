import { Link } from "react-router";

import { NameOrder } from "@/components/name-order";
import { BlurSaveField } from "@/components/user-detail/blur-save-field";
import type { User } from "@/lib/types";

/**
 * What this person is called: by the owner, on their rows and in their emails. Neither field touches their slug,
 * so their row's label, and the share filters that hide it from everyone else, are unaffected.
 */
export function UserNames({ user }: { user: User }) {
  // A typed "Name they see" comes before the nickname everywhere they can read a name.
  const nicknameShows = [user.called.rows, user.called.emails].some((place) => place.order.includes("nickname"));
  const privateNickname = Boolean(user.shown_name) || !nicknameShows;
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
          help={privateNickname ? "Only you see this." : "People can see this too. The lines below show where."}
        />
        <BlurSaveField
          user={user}
          field="shown_name"
          id="user-shown-name"
          label="Name they see"
          placeholder={user.called.rows.name}
          maxLength={60}
          errorText="Couldn’t save this name. Try again."
          help="Used on their rows and in emails. Leave empty to use the next name in the order below."
        />
      </div>
      <dl className="space-y-2 text-sm lg:grid lg:grid-cols-[8rem_fit-content(16rem)_minmax(0,1fr)] lg:gap-x-4 lg:gap-y-2 lg:space-y-0">
        {places.map(([where, called]) => (
          <div
            key={where}
            className="flex flex-wrap items-center gap-x-3 gap-y-1 lg:col-span-3 lg:grid lg:grid-cols-subgrid"
          >
            <dt className="w-32 shrink-0 text-muted-foreground">{where}</dt>
            <dd className="min-w-0 flex-1 font-medium [overflow-wrap:anywhere]">{called.name}</dd>
            <dd className="basis-full">
              <NameOrder order={called.order} source={called.source} />
            </dd>
          </div>
        ))}
      </dl>
      <p className="text-sm text-muted-foreground">
        The first one that’s filled in is used.{" "}
        <Link to="/settings/defaults#names" className="underline underline-offset-4">
          Choose what rows and emails use for everyone
        </Link>
      </p>
      <p className="text-sm text-muted-foreground">
        When the name on their rows changes, rows with {"{user}"} in their name are renamed on Plex. Posters,
        descriptions and names with {"{top_seed}"} or {"{theme}"} change on the next run.
      </p>
    </div>
  );
}
