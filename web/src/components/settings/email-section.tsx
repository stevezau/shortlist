import { useState } from "react";
import { Link, useLocation } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { SavedIndicator } from "@/components/saved-indicator";
import { Segmented } from "@/components/fields/segmented";
import { EmailAccount, Field } from "@/components/settings/email-account";
import { useReportUnsaved } from "@/components/settings/unsaved";
import { EmailPeople } from "@/components/settings/email-people";
import { NoTitlesYet, PreviewCard } from "@/components/settings/email-preview";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { SettingDisclosure } from "@/components/settings/setting-disclosure";
import { resolveSettingsAnchor } from "@/components/settings/sections";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import { ApiError } from "@/lib/api";
import { cannotGet, wantsEmail } from "@/lib/email-audience";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";
import { useEmailPreview, useEmailStatus, useSaveSettings } from "@/lib/queries";
import { emailSetup, findMissingSetup, type SetupStep } from "@/lib/requests/watchlist-setup";
import type { EmailStatus, Settings } from "@/lib/types";

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

/** How many titles of one kind an email may hold. */
type Count = "0" | "1" | "2" | "3" | "5" | "8";
const COUNTS: { value: Count; label: string }[] = [
  { value: "0", label: "None" },
  ...(["1", "2", "3", "5", "8"] as const).map((count) => ({ value: count, label: count })),
];

interface Form {
  enabled: boolean;
  fromName: string;
  subject: string;
  note: string;
  intro: string;
  when: "weekly" | "fortnightly" | "monthly";
  day: number;
  audience: "nobody" | "chosen" | "everyone";
  readyCount: Count;
  count: Count;
  requestIn: "plex" | "overseerr";
  overseerrUrl: string;
  publicUrl: string;
}

function formFrom(settings: Settings): Form {
  const text = (key: string, fallback = "") => String(settings[key] ?? fallback);
  return {
    enabled: settings["email.enabled"] === true,
    fromName: text("email.from_name"),
    subject: text("email.subject"),
    note: text("email.note"),
    intro: text("email.intro"),
    publicUrl: text("email.public_url"),
    when: text("email.when", "weekly") as Form["when"],
    day: Number(settings["email.day"] ?? 4),
    audience: text("email.audience", "nobody") as Form["audience"],
    readyCount: text("email.ready_count", "0") as Count,
    count: text("email.count", "3") as Count,
    requestIn: text("email.request_in", "plex") as Form["requestIn"],
    overseerrUrl: text("email.overseerr_url"),
  };
}

/** A refused address, by its name on this page. */
function named(error: unknown): unknown {
  if (!(error instanceof ApiError)) return error;
  return new ApiError(
    error.status,
    error.message
      .replace("email.public_url: ", "Web address of Shortlist ")
      .replace("email.overseerr_url: ", "Web address of Overseerr "),
  );
}

function changes(form: Form, saved: Form): Settings {
  const keys: Record<keyof Form, [string, unknown]> = {
    enabled: ["email.enabled", form.enabled],
    fromName: ["email.from_name", form.fromName],
    subject: ["email.subject", form.subject],
    note: ["email.note", form.note],
    intro: ["email.intro", form.intro],
    publicUrl: ["email.public_url", form.publicUrl],
    when: ["email.when", form.when],
    day: ["email.day", form.day],
    audience: ["email.audience", form.audience],
    readyCount: ["email.ready_count", Number(form.readyCount)],
    count: ["email.count", Number(form.count)],
    requestIn: ["email.request_in", form.requestIn],
    overseerrUrl: ["email.overseerr_url", form.overseerrUrl],
  };
  return Object.fromEntries(
    (Object.keys(keys) as (keyof Form)[]).filter((key) => form[key] !== saved[key]).map((key) => keys[key]),
  ) as Settings;
}

/** Who the preview is for, and their email as the form stands now. */
function usePreview(status: EmailStatus | undefined, form: Form) {
  const [chosenId, setChosenId] = useState<number | null>(null);
  const candidates = status?.people.filter((person) => !person.restricted) ?? [];
  const person =
    candidates.find((entry) => entry.user_id === chosenId) ??
    candidates.find(
      (entry) => !cannotGet(entry, status?.addresses_read ?? false) && wantsEmail(form.audience, entry.chosen),
    ) ??
    candidates.find((entry) => entry.chosen === true) ??
    candidates.find((entry) => entry.chosen !== false) ??
    candidates[0];
  const preview = useEmailPreview(person?.user_id ?? null, {
    count: Number(form.count),
    ready_count: Number(form.readyCount),
    request_in: form.requestIn,
    subject: useDebouncedValue(form.subject, 400),
    note: useDebouncedValue(form.note, 400),
    intro: useDebouncedValue(form.intro, 400),
  });
  return { candidates, person, preview, choose: setChosenId };
}

/** The kinds of title chosen for the email that this person has none of, in words, or null. */
function missingTitles(name: string, form: Form, held: { ask: number; ready: number }): string | null {
  if (held.ask + held.ready === 0) return `There is nothing to suggest to ${name} yet, so they would get no email.`;
  if (form.count !== "0" && held.ask === 0)
    return `There is nothing for ${name} to request yet, so the email leaves that part out.`;
  if (form.readyCount !== "0" && held.ready === 0)
    return `Nothing in ${name}’s rows is ready for the email yet, so it leaves that part out.`;
  return null;
}

function Preview({
  status,
  form,
  shown,
  findMissing,
  leftOut,
}: {
  status: EmailStatus;
  form: Form;
  shown: ReturnType<typeof usePreview>;
  /** What must be switched on before a run looks for titles the server lacks. */
  findMissing: ReturnType<typeof findMissingSetup>;
  /** What must be switched on before the titles to request go too, while the email goes without them. */
  leftOut: SetupStep | null;
}) {
  const { candidates, person, preview, choose } = shown;
  // Spaces collapsed as the message's own header has them.
  const sender = form.fromName.trim().replace(/\s+/g, " ") || status.default_sender_name;
  if (!person) return <p className="text-sm text-muted-foreground">There is nobody to preview the email for yet.</p>;
  const wantsAsk = form.count !== "0";
  const wantsReady = form.readyCount !== "0";
  const held = preview.data && { ask: preview.data.titles.length, ready: preview.data.ready.length };
  const missing = held && (wantsAsk || wantsReady) ? missingTitles(person.name, form, held) : null;
  return (
    <section aria-labelledby="email-preview-heading" className="min-w-0 space-y-3">
      <h3 id="email-preview-heading" className="font-semibold tracking-tight">
        What {person.name} gets
      </h3>
      {candidates.length > 1 && (
        <Field id="email-preview-person" label="Preview for">
          <Select
            id="email-preview-person"
            value={person.user_id}
            onChange={(event) => choose(Number(event.target.value))}
          >
            {candidates.map((entry) => (
              <option key={entry.user_id} value={entry.user_id}>
                {entry.name}
              </option>
            ))}
          </Select>
        </Field>
      )}
      {preview.data && held && held.ask + held.ready > 0 && (
        <PreviewCard preview={preview.data} sender={sender} address={status.connected_as} />
      )}
      {missing && <NoTitlesYet needs={wantsReady ? null : findMissing}>{missing}</NoTitlesYet>}
      {leftOut?.to && (
        <p className="text-sm">
          The titles to request are left out for now.{" "}
          <Link to={leftOut.to} className="underline underline-offset-4">
            {leftOut.text}
          </Link>
          .
        </p>
      )}
      {preview.isError && <MutationAlert error={preview.error} fallback="Couldn’t build the preview." />}
      {wantsAsk && (
        <p className="text-sm text-muted-foreground">
          With an AI provider set, it picks the titles to request and words the reasons. It is told what they watched
          lately, never who they are.
        </p>
      )}
    </section>
  );
}

/** Settings, Requests, Email: the account it goes from, when it goes, who gets it, and what one person would see. */
export function EmailSection({ settings }: { settings: Settings }) {
  const { pathname, hash } = useLocation();
  const [saved, setSavedForm] = useState(() => formFrom(settings));
  const [form, setForm] = useState(saved);
  const [justSaved, setJustSaved] = useState(false);
  const save = useSaveSettings();
  // Read only while this page is showing: it asks plex.tv for addresses, and every page stays mounted.
  const status = useEmailStatus(
    pathname.startsWith("/settings/requests") && resolveSettingsAnchor(hash.slice(1))?.page === "email",
  );
  const needed = emailSetup(settings, {
    ask: Number(form.count),
    ready: Number(form.readyCount),
    overseerr: form.requestIn === "overseerr",
    overseerrUrl: form.overseerrUrl,
  });
  // The email goes without titles to request while requests are switched off, if it has others.
  const leftOut = needed?.to && form.readyCount !== "0" ? needed : null;
  const sentForm: Form = leftOut ? { ...form, count: "0" } : form;
  const shown = usePreview(status.data, sentForm);
  const standardIntro = shown.preview.data?.standard_intro;

  const set = <K extends keyof Form>(key: K, value: Form[K]) => {
    setJustSaved(false);
    setForm((current) => ({ ...current, [key]: value }));
  };
  const patch = changes(form, saved);
  const dirty = Object.keys(patch).length > 0;
  useReportUnsaved(dirty);
  const connected = Boolean(status.data?.connected_as);
  const reworded = [saved.fromName, saved.subject, saved.note, saved.intro].some(Boolean);
  // Disconnecting switches the email off on the server, so the form must not still show it on.
  const switchedOff = () => {
    setSavedForm((current) => ({ ...current, enabled: false }));
    setForm((current) => ({ ...current, enabled: false }));
  };
  const submit = () =>
    save.mutate(patch, {
      onSuccess: (stored) => {
        // The server trims addresses copied from the browser's address bar.
        const { publicUrl, overseerrUrl } = formFrom(stored);
        setSavedForm({ ...form, publicUrl, overseerrUrl });
        setForm((current) => ({
          ...current,
          publicUrl: current.publicUrl === form.publicUrl ? publicUrl : current.publicUrl,
          overseerrUrl: current.overseerrUrl === form.overseerrUrl ? overseerrUrl : current.overseerrUrl,
        }));
        setJustSaved(true);
      },
    });

  return (
    <SettingsSection
      id="email"
      title="Email"
      description="Send each person a few titles they’d like: some ready to watch, some to request, or both."
    >
      {status.data?.safe_mode && <p className="text-sm text-warning">Safe mode is on, so no email is sent.</p>}

      <div className="grid gap-6 xl:grid-cols-2 xl:items-start">
        <SettingsPanel className="min-w-0">
          <EmailAccount settings={settings} status={status} dirty={dirty} onDisconnected={switchedOff} />
          <div className="flex items-start justify-between gap-4 p-4 sm:px-5">
            <div className="space-y-0.5">
              <Label htmlFor="email-enabled">Send people the email</Label>
              {needed ? (
                <p className="text-sm text-muted-foreground">
                  {needed.to ? (
                    <>
                      <Link to={needed.to} className="underline underline-offset-4">
                        {needed.text}
                      </Link>
                      {form.readyCount !== "0" && ", or set Titles to request to None."}
                    </>
                  ) : (
                    needed.text
                  )}
                </p>
              ) : (
                status.data && !connected && (
                  <p className="text-sm text-muted-foreground">Connect an account first.</p>
                )
              )}
            </div>
            <Switch
              id="email-enabled"
              checked={form.enabled}
              disabled={(needed !== null || !connected) && !form.enabled}
              onCheckedChange={(on) => set("enabled", on)}
            />
          </div>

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
              {form.audience !== "nobody" && status.data && (
                <EmailPeople status={status.data} audience={form.audience} />
              )}
            </div>
            <Segmented<Form["when"]>
              legend="When"
              value={form.when}
              options={[
                { value: "weekly", label: `Every ${DAYS[form.day]}` },
                { value: "fortnightly", label: "Every 2 weeks" },
                { value: "monthly", label: "First of the month" },
              ]}
              onChange={(value) => set("when", value)}
            />
            {form.when !== "monthly" && (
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
            {status.data?.send_time && (
              <p className="!mt-2 text-sm text-muted-foreground">Sent at {status.data.send_time}.</p>
            )}
            <div className="space-y-2">
              <Segmented<Count>
                legend="Titles ready to watch"
                value={form.readyCount}
                options={COUNTS}
                onChange={(value) => set("readyCount", value)}
              />
              <p className="text-sm text-muted-foreground">
                From the top of each person’s own rows, leaving out what they’ve watched or blocked.
              </p>
            </div>
            <div className="space-y-2">
              <Segmented<Count>
                legend="Titles to request"
                value={form.count}
                options={COUNTS}
                onChange={(value) => set("count", value)}
              />
              <p className="text-sm text-muted-foreground">Titles they’d like that your server doesn’t have.</p>
            </div>
            {form.count !== "0" && (
              <Segmented<Form["requestIn"]>
                legend="How they request one"
                value={form.requestIn}
                options={[
                  { value: "plex", label: "Plex Watchlist" },
                  { value: "overseerr", label: "Overseerr" },
                ]}
                onChange={(value) => set("requestIn", value)}
              />
            )}
            {form.count !== "0" && form.requestIn === "overseerr" && (
              <Field id="email-overseerr-url" label="Web address of Overseerr">
                <Input
                  id="email-overseerr-url"
                  type="url"
                  value={form.overseerrUrl}
                  placeholder="https://requests.example.com"
                  aria-describedby="email-overseerr-url-hint"
                  onChange={(event) => set("overseerrUrl", event.target.value)}
                />
                <p id="email-overseerr-url-hint" className="text-sm text-muted-foreground">
                  The address people use to open it away from your home. Jellyseerr and Seerr work too.
                </p>
              </Field>
            )}
          </div>
          <SettingDisclosure title="Change the wording" value={reworded ? "Your words" : "Standard"} defaultOpen={reworded}>
            <div className="space-y-5">
              <Field id="email-from-name" label="Sender name">
                <Input
                  id="email-from-name"
                  value={form.fromName}
                  placeholder={status.data?.default_sender_name}
                  onChange={(event) => set("fromName", event.target.value)}
                />
              </Field>
              <Field id="email-subject" label="Subject">
                <Input
                  id="email-subject"
                  value={form.subject}
                  maxLength={150}
                  placeholder={shown.preview.data?.subject}
                  onChange={(event) => set("subject", event.target.value)}
                />
              </Field>
              <Field id="email-note" label="Your message">
                <Textarea
                  id="email-note"
                  value={form.note}
                  maxLength={600}
                  placeholder="Optional"
                  onChange={(event) => set("note", event.target.value)}
                />
              </Field>
              {form.count !== "0" && (
                <Field id="email-intro" label="How to ask">
                  <Textarea
                    id="email-intro"
                    className="min-h-28"
                    value={form.intro}
                    maxLength={600}
                    placeholder={standardIntro}
                    aria-describedby={form.intro ? "email-intro-hint" : undefined}
                    onChange={(event) => set("intro", event.target.value)}
                  />
                  {form.intro ? (
                    <p id="email-intro-hint" className="text-sm text-muted-foreground">
                      These stay as you wrote them if you change how people request. Clear the box for the standard words.
                    </p>
                  ) : (
                    standardIntro && (
                      <Button variant="outline" size="sm" onClick={() => set("intro", standardIntro)}>
                        Edit these words
                      </Button>
                    )
                  )}
                </Field>
              )}
            </div>
          </SettingDisclosure>
          <div className="space-y-5 p-4 sm:px-5">
            <Field id="email-public-url" label="Web address of Shortlist (optional)">
              <Input
                id="email-public-url"
                type="url"
                value={form.publicUrl}
                placeholder="https://shortlist.example.com"
                onChange={(event) => set("publicUrl", event.target.value)}
              />
              <p className="text-sm text-muted-foreground">
                Fill this in only if Shortlist opens from outside your home. Each email then ends with a link that stops
                the emails.
              </p>
            </Field>
            <div className="flex flex-wrap items-center gap-2">
              {/* Amber only with something to save, so it never competes with Connect above. */}
              <Button variant={dirty ? "default" : "outline"} onClick={submit} disabled={!dirty || save.isPending}>
                Save email
              </Button>
              <SavedIndicator show={justSaved} />
            </div>
            {save.isError && (
              <MutationAlert error={named(save.error)} fallback="Couldn’t save. Nothing changed." onRetry={submit} />
            )}
          </div>
        </SettingsPanel>

        {status.data && (
          <Preview
            status={status.data}
            form={sentForm}
            shown={shown}
            findMissing={findMissingSetup(settings)}
            leftOut={leftOut}
          />
        )}
      </div>
    </SettingsSection>
  );
}
