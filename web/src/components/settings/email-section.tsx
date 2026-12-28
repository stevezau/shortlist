import { useState } from "react";
import { Link, useParams } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { SavedIndicator } from "@/components/saved-indicator";
import { Segmented } from "@/components/fields/segmented";
import { EmailAccount, Field } from "@/components/settings/email-account";
import { useReportUnsaved } from "@/components/settings/unsaved";
import { EmailPeople } from "@/components/settings/email-people";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { SettingDisclosure } from "@/components/settings/setting-disclosure";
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
import { watchlistSetup } from "@/lib/requests/watchlist-setup";
import type { EmailPreview, EmailStatus, Settings } from "@/lib/types";
import { cn } from "@/lib/utils";

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

interface Form {
  enabled: boolean;
  fromName: string;
  subject: string;
  note: string;
  intro: string;
  when: "weekly" | "fortnightly" | "monthly";
  day: number;
  audience: "nobody" | "chosen" | "everyone";
  count: "3" | "5" | "8";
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
    count: text("email.count", "3") as Form["count"],
  };
}

/** A refused address, by its name on this page. */
function named(error: unknown): unknown {
  if (!(error instanceof ApiError)) return error;
  return new ApiError(error.status, error.message.replace("email.public_url: ", "Web address of Shortlist "));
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
    count: ["email.count", Number(form.count)],
  };
  return Object.fromEntries(
    (Object.keys(keys) as (keyof Form)[]).filter((key) => form[key] !== saved[key]).map((key) => keys[key]),
  ) as Settings;
}

function Paragraphs({ text, className }: { text: string; className?: string }) {
  return text.split("\n").map((line, index) => (
    <p key={index} className={cn("text-[15px] leading-6", className)}>
      {line}
    </p>
  ));
}

function PreviewCard({ preview, sender, address }: { preview: EmailPreview; sender: string; address: string | null }) {
  if (preview.titles.length === 0) {
    return (
      <p className="rounded-xl border bg-card p-5 text-sm text-muted-foreground">
        Nothing to offer them yet, so they would get no email. Titles are added each time your rows run.
      </p>
    );
  }
  return (
    <div className="space-y-4 break-words rounded-xl bg-white p-5 text-[#1a1a1e] sm:p-7">
      <div className="space-y-1 border-b border-[#e2e2e6] pb-3">
        <p className="font-semibold">{preview.subject}</p>
        <p className="text-sm text-[#55555c]">
          From {sender}
          {address && ` <${address}>`}
        </p>
      </div>
      <p className="text-xl font-semibold">{preview.heading}</p>
      {preview.note && <Paragraphs text={preview.note} />}
      <Paragraphs text={preview.intro} className="text-[#55555c]" />
      <ul>
        {preview.titles.map((title) => (
          <li key={`${title.media}-${title.title}-${title.year}`} className="flex gap-4 border-t border-[#e2e2e6] py-4">
            {title.poster_url ? (
              <img src={title.poster_url} alt="" width={64} height={96} className="h-24 w-16 shrink-0 rounded-md" />
            ) : (
              <div className="h-24 w-16 shrink-0 rounded-md bg-[#d8d8de]" />
            )}
            <div className="min-w-0 space-y-2">
              <div>
                <p className="font-semibold">{title.year ? `${title.title} (${title.year})` : title.title}</p>
                {title.genres && <p className="text-sm text-[#55555c]">{title.genres}</p>}
              </div>
              <p className="text-[15px] leading-6 text-[#55555c]">{title.reason}</p>
              <div className="flex flex-wrap items-center gap-x-3.5 gap-y-2 text-[15px]">
                <span className="rounded-lg bg-[#f5b722] px-4 py-2 font-semibold">{preview.button}</span>
                <span className="text-[#55555c] underline">{preview.more}</span>
              </div>
            </div>
          </li>
        ))}
      </ul>
      <p className="border-t border-[#e2e2e6] pt-3 text-sm text-[#55555c]">{preview.footer}</p>
    </div>
  );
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
  const preview = useEmailPreview(person?.user_id ?? null, Number(form.count), {
    subject: useDebouncedValue(form.subject, 400),
    note: useDebouncedValue(form.note, 400),
    intro: useDebouncedValue(form.intro, 400),
  });
  return { candidates, person, preview, choose: setChosenId };
}

function Preview({ status, form, shown }: { status: EmailStatus; form: Form; shown: ReturnType<typeof usePreview> }) {
  const { candidates, person, preview, choose } = shown;
  // Spaces collapsed as the message's own header has them.
  const sender = form.fromName.trim().replace(/\s+/g, " ") || status.default_sender_name;
  if (!person) return <p className="text-sm text-muted-foreground">There is nobody to preview the email for yet.</p>;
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
      {preview.data ? <PreviewCard preview={preview.data} sender={sender} address={status.connected_as} /> : null}
      {preview.isError && <MutationAlert error={preview.error} fallback="Couldn’t build the preview." />}
      <p className="text-sm text-muted-foreground">
        With an AI provider set, it picks the titles and words the reasons. It is told what they watched lately, never
        who they are.
      </p>
    </section>
  );
}

/** Settings, Requests from people, Email: the account it goes from, when it goes, who gets it, and what one person would see. */
export function EmailSection({ settings }: { settings: Settings }) {
  const { tab } = useParams();
  const [saved, setSavedForm] = useState(() => formFrom(settings));
  const [form, setForm] = useState(saved);
  const [justSaved, setJustSaved] = useState(false);
  const save = useSaveSettings();
  // Read only while this tab is showing: it asks plex.tv for addresses, and every tab stays mounted.
  const status = useEmailStatus(tab === "ask");
  const shown = usePreview(status.data, form);
  const standardIntro = shown.preview.data?.standard_intro;

  const set = <K extends keyof Form>(key: K, value: Form[K]) => {
    setJustSaved(false);
    setForm((current) => ({ ...current, [key]: value }));
  };
  const patch = changes(form, saved);
  const dirty = Object.keys(patch).length > 0;
  useReportUnsaved(dirty);
  const needed = watchlistSetup(settings);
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
        // The server trims an address copied from the browser's address bar.
        const { publicUrl } = formFrom(stored);
        setSavedForm({ ...form, publicUrl });
        setForm((current) => (current.publicUrl === form.publicUrl ? { ...current, publicUrl } : current));
        setJustSaved(true);
      },
    });

  return (
    <SettingsSection
      id="email"
      title="Email"
      description="Send each person a few titles they’d like that your server doesn’t have. Each opens in Plex, where they can add it to their Watchlist."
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
                  <Link to={needed.to} className="underline underline-offset-4">
                    {needed.text}
                  </Link>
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
            <Segmented<Form["count"]>
              legend="Titles in each email"
              value={form.count}
              options={[
                { value: "3", label: "3" },
                { value: "5", label: "5" },
                { value: "8", label: "8" },
              ]}
              onChange={(value) => set("count", value)}
            />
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
                    These stay as you wrote them if you change Watchlist requests. Clear the box for the standard words.
                  </p>
                ) : (
                  standardIntro && (
                    <Button variant="outline" size="sm" onClick={() => set("intro", standardIntro)}>
                      Edit these words
                    </Button>
                  )
                )}
              </Field>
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

        {status.data && <Preview status={status.data} form={form} shown={shown} />}
      </div>
    </SettingsSection>
  );
}
