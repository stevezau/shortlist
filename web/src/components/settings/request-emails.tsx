import { useState } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { SwitchRow } from "@/components/settings/email-account";
import { useSaveSettings } from "@/lib/queries";
import { BOTH_REQUEST_EMAILS, REQUEST_EMAILS } from "@/lib/request-emails";
import type { Settings } from "@/lib/types";

function ConnectFirst() {
  return (
    <p className="text-sm text-muted-foreground">
      To email people about their requests,{" "}
      <Link to="/settings/requests#email" className="underline underline-offset-4 hover:text-foreground">
        connect an email account
      </Link>
      .
    </p>
  );
}

/** "Nobody yet" is about the picks email, so it does not hold these back. */
const whoGetsThem = (settings: Settings) =>
  settings["email.audience"] === "chosen"
    ? "They go to the people you chose under Email."
    : "They go to everyone with an email address on their Plex account, except people you switched off and accounts with an age limit.";

/** Before the row is turned on: whether that also switches on both emails. */
export function RequestEmailsChoice({
  settings,
  account,
  checked,
  onChange,
}: {
  settings: Settings;
  account: boolean;
  checked: boolean;
  onChange: (on: boolean) => void;
}) {
  if (!account) return <ConnectFirst />;
  return (
    <SwitchRow
      id="trailers-emails"
      label={BOTH_REQUEST_EMAILS}
      hint={whoGetsThem(settings)}
      checked={checked}
      onChange={onChange}
    />
  );
}

function EmailSwitch({ id, label, saved }: { id: string; label: string; saved: boolean }) {
  const [on, setOn] = useState<boolean>();
  const save = useSaveSettings();
  // The Email page switches these too, so what was pressed here is forgotten once the saved value agrees.
  if (on !== undefined && on === saved && !save.isPending) setOn(undefined);
  const change = (next: boolean) => {
    setOn(next);
    save.mutate({ [id]: next }, { onError: () => setOn(undefined) });
  };
  return (
    <>
      <SwitchRow id={id} label={label} checked={on ?? saved} onChange={change} />
      {save.isError && <MutationAlert error={save.error} fallback="Couldn’t save. Nothing changed. Try again." />}
    </>
  );
}

/** The two emails, each saved as it is switched. */
export function RequestEmails({ settings, account }: { settings: Settings; account: boolean }) {
  if (!account) return <ConnectFirst />;
  return (
    <div className="space-y-3">
      {REQUEST_EMAILS.map(({ key, label }) => (
        <EmailSwitch key={key} id={key} label={label} saved={Boolean(settings[key])} />
      ))}
      <p className="text-sm text-muted-foreground">{whoGetsThem(settings)}</p>
    </div>
  );
}
