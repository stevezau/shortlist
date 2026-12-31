import { useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { CronInput } from "@/components/fields/cron-input";
import { Segmented } from "@/components/fields/segmented";
import { Field, SwitchRow } from "@/components/settings/email-account";
import type { Form, SetField } from "@/components/settings/email-form";
import { EmailPeople } from "@/components/settings/email-people";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { cronFromTime, dailyCronTime, isAtMostWeekly } from "@/lib/cron";
import { type useEmailStatus, useSendEmailTest } from "@/lib/queries";

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

/** The time of day the email goes. A schedule written by hand that is no such time shows under Custom. */
function SendTime({
  cron,
  standard,
  onChange,
}: {
  cron: string;
  standard: string | null;
  onChange: (cron: string) => void;
}) {
  // A time box with a part cleared reports "", which is no time at all: the last whole one is kept.
  const [cleared, setCleared] = useState(false);
  const time = cron ? dailyCronTime(cron) : standard;
  if (!time) {
    return (
      <p className="text-sm text-muted-foreground">Its time is a schedule of its own. Choose Custom to see it.</p>
    );
  }
  return (
    <Field id="email-time" label="Time">
      <Input
        id="email-time"
        type="time"
        className="w-36"
        value={cleared ? "" : time}
        aria-describedby="email-time-hint"
        onBlur={() => setCleared(false)}
        onChange={(event) => {
          const next = cronFromTime(event.target.value);
          setCleared(next === null);
          if (next) onChange(next);
        }}
      />
    </Field>
  );
}

/** Sends the picks email as it is saved. */
function TestSend({ dirty }: { dirty: boolean }) {
  const test = useSendEmailTest();
  return (
    <div className="space-y-2 p-4 sm:px-5">
      <Button variant="outline" size="sm" onClick={() => test.mutate()} disabled={dirty || test.isPending}>
        {test.isPending ? "Sending…" : "Send a test to me"}
      </Button>
      {dirty && <p className="text-sm text-muted-foreground">Press Save email first, then send.</p>}
      {test.data && (
        <p role="status" className={test.data.ok ? "text-sm text-success" : "text-sm text-destructive-text"}>
          {test.data.message}
        </p>
      )}
      {test.isError && <MutationAlert error={test.error} fallback="Couldn’t send the test." />}
    </div>
  );
}

/** Settings, Email, Picks, "Sending": who gets it and when. */
export function EmailSending({
  form,
  set,
  status,
  dirty,
  revision,
}: {
  form: Form;
  set: SetField;
  status: ReturnType<typeof useEmailStatus>;
  /** Unsaved changes, which a test would not use. */
  dirty: boolean;
  /** Goes up when changes are thrown away, so a half-typed schedule goes with them. */
  revision: number;
}) {
  const data = status.data;
  // Custom starts from the schedule that was chosen, and leaving it keeps its time of day when it names one.
  const setWhen = (when: Form["when"]) => {
    const time = (form.sendCron ? dailyCronTime(form.sendCron) : data?.send_time) ?? "06:00";
    const [hour, minute] = time.split(":").map(Number);
    if (when === "custom" && form.when !== "custom") {
      const day = form.when === "monthly" ? "1 * *" : `* * ${(form.day + 1) % 7}`;
      set("sendCron", `${minute} ${hour} ${day}`);
    } else if (when !== "custom" && form.when === "custom") {
      const [minute = "", hour = ""] = form.sendCron.split(" ");
      set("sendCron", cronFromTime(`${hour}:${minute.padStart(2, "0")}`) ?? "0 6 * * *");
    }
    set("when", when);
  };
  const byWeek = form.when === "weekly" || form.when === "fortnightly";

  return (
    <div className="divide-y">
      <div className="space-y-5 p-4 sm:px-5">
        <div className="space-y-2">
          <Segmented<Form["audience"]>
            legend="Who gets it"
            value={form.audience}
            options={[
              { value: "nobody", label: "Nobody yet" },
              { value: "chosen", label: "Choose people" },
              { value: "everyone", label: "Everyone" },
            ]}
            onChange={(value) => set("audience", value)}
          />
          {form.audience === "nobody" && form.enabled && (
            <p className="text-sm text-warning">Nobody gets it until you choose who.</p>
          )}
          {form.audience !== "nobody" && data && (
            <>
              <EmailPeople status={data} audience={form.audience} />
              <p className="text-sm text-muted-foreground">
                To use another address, or several, open the person’s page.
              </p>
            </>
          )}
        </div>
        <SwitchRow
          id="email-skip-quiet"
          label="Skip people who have gone quiet"
          hint="Leaves out anyone who hasn’t watched anything since their last email."
          checked={form.skipQuiet}
          onChange={(on) => set("skipQuiet", on)}
        />
      </div>
      <div className="space-y-5 p-4 sm:px-5">
        <Segmented<Form["when"]>
          legend="When"
          value={form.when}
          options={[
            { value: "weekly", label: "Every week" },
            { value: "fortnightly", label: "Every 2 weeks" },
            { value: "monthly", label: "First of the month" },
            { value: "custom", label: "Custom" },
          ]}
          onChange={setWhen}
        />
        {form.when === "custom" ? (
          <Field id="email-cron" label="Schedule">
            <CronInput
              key={revision}
              id="email-cron"
              value={form.sendCron}
              onChange={(cron) => set("sendCron", cron)}
              example="tuesdays at 7pm"
              hint="Try “tuesdays at 7pm”, or a cron like 0 19 1,15 * * for the 1st and 15th. Once a week at most."
              refuse={(cron) => (isAtMostWeekly(cron) ? null : "An email goes once a week at most. Choose one day a week, or dates 7 days or more apart.")}
            />
          </Field>
        ) : (
          data && (
            <div className="space-y-2">
              <div className="grid gap-4 sm:grid-cols-2">
                {byWeek && (
                  <Field id="email-day" label="Day">
                    <Select id="email-day" value={form.day} onChange={(event) => set("day", Number(event.target.value))}>
                      {DAYS.map((day, index) => (
                        <option key={day} value={index}>
                          {day}
                        </option>
                      ))}
                    </Select>
                  </Field>
                )}
                <SendTime cron={form.sendCron} standard={data.send_time} onChange={(cron) => set("sendCron", cron)} />
              </div>
              <p id="email-time-hint" className="text-sm text-muted-foreground">
                Pick a time after the night’s runs, in your server’s time zone.
              </p>
            </div>
          )
        )}
      </div>
      <div className="p-4 sm:px-5">
        <Field id="email-public-url" label="Web address of Shortlist (optional)">
          <Input
            id="email-public-url"
            type="url"
            value={form.publicUrl}
            placeholder="https://shortlist.example.com"
            aria-describedby="email-public-url-hint"
            onChange={(event) => set("publicUrl", event.target.value)}
          />
          <p id="email-public-url-hint" className="text-sm text-muted-foreground">
            If Shortlist opens from outside your home, this adds a link to each email that stops the emails.
          </p>
        </Field>
      </div>
      {/* What the last test said is about the account it went from. */}
      {data?.connected_as && <TestSend key={data.connected_as} dirty={dirty} />}
    </div>
  );
}
