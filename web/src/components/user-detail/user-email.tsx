import { useState } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { SavedIndicator } from "@/components/saved-indicator";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { BlurSaveField } from "@/components/user-detail/blur-save-field";
import { usePatchUser, useSettings } from "@/lib/queries";
import { emailsRequests } from "@/lib/request-emails";
import type { User } from "@/lib/types";

/** Whether this person would be emailed now, and the switch that changes it. */
export function UserEmail({ user }: { user: User }) {
  const patchUser = usePatchUser();
  const [saved, setSaved] = useState(false);
  const settings = useSettings();
  const chosen = settings.data?.["email.audience"];
  // The emails about people's own requests go to everyone unless the owner chose people.
  const aboutRequests = settings.data !== undefined && emailsRequests(settings.data);
  const audience = chosen === "nobody" && aboutRequests ? "everyone" : chosen;
  const wanted = audience === "everyone" ? user.email_picks !== false : audience === "chosen" && user.email_picks === true;
  // Why nothing they could switch here would send them anything.
  const blocked =
    audience === "nobody"
      ? "Nobody gets the email yet. Choose who does there."
      : user.restriction_profile
        ? "This account has a Plex restriction profile, so it gets nothing."
        : !user.enabled
          ? "They are off in Shortlist, so they get nothing."
          : null;

  const save = (on: boolean) => {
    setSaved(false);
    patchUser.mutate({ id: user.id, patch: { email_picks: on } }, { onSuccess: () => setSaved(true) });
  };

  return (
    <div className="space-y-3 break-words">
      <div className="flex items-start justify-between gap-4">
        <div className="max-w-prose space-y-0.5">
          <div className="flex items-center gap-2">
            <Label htmlFor="user-email-picks">Email them</Label>
            <SavedIndicator show={saved} />
          </div>
          <p className="text-sm text-muted-foreground">
            Titles they’d like, and news about their requests. Set up under{" "}
            <Link to="/settings/requests#email" className="underline underline-offset-4">
              Settings, Requests, Email
            </Link>
            .
          </p>
          {blocked && <p className="text-sm text-muted-foreground">{blocked}</p>}
        </div>
        <Switch
          id="user-email-picks"
          checked={wanted && !blocked}
          onCheckedChange={save}
          disabled={patchUser.isPending || !settings.data || blocked !== null}
        />
      </div>
      {patchUser.isError && (
        <MutationAlert
          error={patchUser.error}
          fallback="Couldn’t save. Nothing changed."
          onRetry={() => save(patchUser.variables.patch.email_picks === true)}
        />
      )}
      <BlurSaveField
        key={user.id}
        user={user}
        field="email_address"
        id="user-email-address"
        label="Email address"
        placeholder=""
        maxLength={254}
        help="Leave empty to use the address on their Plex account. For more than one, put ; between them."
        errorText="Couldn’t save. Nothing changed."
      />
    </div>
  );
}
