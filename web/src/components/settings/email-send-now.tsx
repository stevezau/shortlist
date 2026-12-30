import { useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { PeopleTicks } from "@/components/settings/email-people";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { cannotGet } from "@/lib/email-audience";
import { joinList, people, plural } from "@/lib/format";
import { useSendEmailNow } from "@/lib/queries";
import type { EmailStatus } from "@/lib/types";

/** Above this many people the question counts them instead of naming them. */
const NAMED = 5;

const day = (date: string) =>
  new Date(`${date}T12:00:00`).toLocaleDateString(undefined, { month: "short", day: "numeric" });

/** Sends the email now to the people ticked here, after asking once more. Nobody is ticked to begin with. */
export function EmailSendNow({ status, disabled }: { status: EmailStatus; disabled: boolean }) {
  const [open, setOpen] = useState(false);
  const [ticked, setTicked] = useState<ReadonlySet<number>>(new Set());
  const [asking, setAsking] = useState(false);
  const send = useSendEmailNow();

  const why = (person: EmailStatus["people"][number]) =>
    cannotGet(person, status.addresses_read) ?? (person.stopped ? "Stopped it themselves" : null);
  const able = status.people.filter((person) => !why(person));
  const chosen = able.filter((person) => ticked.has(person.user_id));
  const emails = plural(chosen.length, "email");

  const change = (next: boolean) => {
    if (next) {
      setTicked(new Set());
      setAsking(false);
      send.reset();
    }
    setOpen(next);
  };
  const tick = (id: number, on: boolean) =>
    setTicked((current) => {
      const next = new Set(current);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });

  return (
    <>
      <Button variant="outline" size="sm" onClick={() => change(true)} disabled={disabled || status.safe_mode}>
        Send now…
      </Button>
      <Dialog open={open} onOpenChange={change}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{asking ? `Send ${emails} now?` : "Send the email now"}</DialogTitle>
            <DialogDescription>
              {asking
                ? `${
                    chosen.length > NAMED ? people(chosen.length) : joinList(chosen.map((p) => p.name))
                  } will get it in the next few minutes. An email can’t be taken back.`
                : "Tick who gets it. It goes even if the email is switched off, and the next scheduled one still goes."}
            </DialogDescription>
          </DialogHeader>
          {!asking && (
            <div className="space-y-2">
              <PeopleTicks
                status={status}
                why={why}
                checked={(person) => ticked.has(person.user_id)}
                note={(person) => (person.last_sent ? `Last sent ${day(person.last_sent)}` : person.address)}
                onChange={(person, on) => tick(person.user_id, on)}
              />
              {able.length > 1 && (
                <Button
                  variant="ghost"
                  size="sm"
                  onClick={() =>
                    setTicked(new Set(chosen.length === able.length ? [] : able.map((person) => person.user_id)))
                  }
                >
                  {chosen.length === able.length ? "Untick everyone" : "Tick everyone"}
                </Button>
              )}
            </div>
          )}
          {send.isError && <MutationAlert error={send.error} fallback="Couldn’t start sending. Nothing was sent." />}
          <DialogFooter>
            <Button variant="outline" onClick={() => (asking ? setAsking(false) : change(false))} disabled={send.isPending}>
              {asking ? "Back" : "Cancel"}
            </Button>
            {asking ? (
              <Button
                disabled={send.isPending}
                onClick={() => send.mutate(chosen.map((person) => person.user_id), { onSuccess: () => setOpen(false) })}
              >
                {send.isPending ? "Starting…" : `Yes, send ${emails}`}
              </Button>
            ) : (
              <Button disabled={chosen.length === 0} onClick={() => setAsking(true)}>
                {chosen.length === 0 ? "Choose people" : `Send to ${people(chosen.length)}`}
              </Button>
            )}
          </DialogFooter>
        </DialogContent>
      </Dialog>
      {send.isSuccess && !open && (
        <p role="status" className="basis-full text-sm text-success">
          Sending {emails}. Activity, Jobs says how it went.
        </p>
      )}
    </>
  );
}
