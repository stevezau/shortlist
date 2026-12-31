import { Link } from "react-router";

import { type Form, REQUEST_SWITCHES, type SetField } from "@/components/settings/email-form";
import { EmailSendNow } from "@/components/settings/email-send-now";
import { Label } from "@/components/ui/label";
import { Switch } from "@/components/ui/switch";
import { cannotGet, wantsEmail } from "@/lib/email-audience";
import { people } from "@/lib/format";
import { REQUEST_EMAILS } from "@/lib/request-emails";
import type { emailSetup, SetupStep } from "@/lib/requests/watchlist-setup";
import { textLinkClass } from "@/lib/text-link";
import type { EmailStatus, RequestEmailKind } from "@/lib/types";
import { wallClock } from "@/lib/when";

/** What the switch's own line says: who gets the email and when it next goes, or why nothing is sent. */
function sendingLine(status: EmailStatus, form: Form, saved: Form): string {
  if (!form.enabled) return "Off. Nothing is sent on a schedule.";
  const count = status.people.filter(
    (person) => !cannotGet(person, status.addresses_read) && wantsEmail(form.audience, person.chosen),
  ).length;
  if (count === 0) return "Nobody is chosen yet, so nothing is sent.";
  const gets = `${people(count)} ${count === 1 ? "gets" : "get"} it.`;
  // The server worked the time out from what is saved, so it says nothing about a schedule changed here.
  const moved = (["enabled", "when", "day", "sendCron"] as const).some((key) => form[key] !== saved[key]);
  if (moved || status.safe_mode || !status.next_send) return gets;
  return `${gets} Next email: ${wallClock(status.next_send)}`;
}

function SetupLink({ step }: { step: Required<SetupStep> }) {
  return (
    <Link to={step.to} className="underline underline-offset-4">
      {step.text}
    </Link>
  );
}

/** The picks email's switch, its line and Send now. */
export function PicksStrip({
  form,
  saved,
  set,
  status,
  needed,
  dirty,
}: {
  form: Form;
  saved: Form;
  set: SetField;
  status: EmailStatus | undefined;
  needed: ReturnType<typeof emailSetup>;
  dirty: boolean;
}) {
  const connected = Boolean(status?.connected_as);
  return (
    <>
      <Switch
        id="email-enabled"
        checked={form.enabled}
        disabled={(needed !== null || !connected) && !form.enabled}
        onCheckedChange={(on) => set("enabled", on)}
      />
      <div className="min-w-0 flex-1 basis-48 space-y-0.5">
        <Label htmlFor="email-enabled">Send people the email</Label>
        {needed ? (
          <p className="text-sm text-muted-foreground">
            {needed.to ? (
              <>
                <SetupLink step={{ to: needed.to, text: needed.text }} />
                {form.readyCount !== "0" && ", or set Titles to request to None."}
              </>
            ) : (
              needed.text
            )}
          </p>
        ) : (
          status && (
            <p className="text-sm text-muted-foreground">
              {connected ? sendingLine(status, form, saved) : "Connect an account first."}
            </p>
          )
        )}
      </div>
      {status && connected && <EmailSendNow status={status} disabled={dirty} />}
    </>
  );
}

const LINES: Record<RequestEmailKind, { everyone: string; chosen: string }> = {
  asked: {
    everyone: "Goes to whoever added the title to their Plex Watchlist.",
    chosen: "Goes to whoever added the title to their Plex Watchlist, if you chose them under Picks, Sending.",
  },
  arrived: {
    everyone: "Goes to whoever added the title. Each person gets at most one every 30 minutes.",
    chosen:
      "Goes to whoever added the title, if you chose them under Picks, Sending. Each person gets at most one every 30 minutes.",
  },
};

/** The switch of the "asked" or "arrived" email, saved with the rest of the form. */
export function RequestStrip({
  kind,
  checked,
  audience,
  status,
  needed,
  onChange,
  onConnect,
}: {
  kind: RequestEmailKind;
  checked: boolean;
  audience: Form["audience"];
  status: EmailStatus | undefined;
  /** What must be switched on before anything added to a Watchlist does anything. */
  needed: Required<SetupStep> | null;
  onChange: (on: boolean) => void;
  /** Goes to where an account is connected. */
  onConnect: () => void;
}) {
  const id = `email-${kind}-on`;
  const connected = Boolean(status?.connected_as);
  const label = REQUEST_EMAILS.find((entry) => entry.key === REQUEST_SWITCHES[kind])!.label;
  return (
    <>
      <Switch id={id} checked={checked} disabled={(needed !== null || !connected) && !checked} onCheckedChange={onChange} />
      <div className="min-w-0 flex-1 basis-48 space-y-0.5">
        <Label htmlFor={id}>{label}</Label>
        {needed ? (
          <p className="text-sm text-muted-foreground">
            <SetupLink step={needed} />
          </p>
        ) : (
          status && (
            <p className="text-sm text-muted-foreground">
              {connected ? (
                LINES[kind][audience === "chosen" ? "chosen" : "everyone"]
              ) : (
                <button type="button" className={textLinkClass} onClick={onConnect}>
                  Connect an account first
                </button>
              )}
            </p>
          )
        )}
      </div>
    </>
  );
}
