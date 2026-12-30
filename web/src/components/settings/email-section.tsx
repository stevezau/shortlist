import { useState } from "react";
import { Link, useLocation } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { SavedIndicator } from "@/components/saved-indicator";
import { CronInput } from "@/components/fields/cron-input";
import { Segmented } from "@/components/fields/segmented";
import { FormatTextarea } from "@/components/fields/format-textarea";
import { EmailAccount, Field } from "@/components/settings/email-account";
import { EmailDesign, type EmailStyle, type ImagePosition } from "@/components/settings/email-design";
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
import { ApiError } from "@/lib/api";
import { cronFromTime, dailyCronTime, isAtMostWeekly } from "@/lib/cron";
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
  standardWords: boolean;
  readyText: string;
  intro: string;
  when: "weekly" | "fortnightly" | "monthly" | "custom";
  day: number;
  audience: "nobody" | "chosen" | "everyone";
  media: "both" | "movie" | "show";
  readyCount: Count;
  count: Count;
  requestIn: "plex" | "overseerr";
  overseerrUrl: string;
  publicUrl: string;
  style: EmailStyle;
  buttonColor: string;
  imagePosition: ImagePosition;
  imageUrl: string;
  requestButtonColor: string;
  imdbLinks: boolean;
  kindLabels: boolean;
  descriptions: boolean;
  heading: string;
  inboxLine: string;
  /** `email.send_cron`, "" for the standard time. */
  sendCron: string;
  closing: string;
}

function formFrom(settings: Settings): Form {
  const text = (key: string, fallback = "") => String(settings[key] ?? fallback);
  return {
    enabled: settings["email.enabled"] === true,
    fromName: text("email.from_name"),
    subject: text("email.subject"),
    note: text("email.note"),
    standardWords: settings["email.standard_words"] !== false,
    readyText: text("email.ready_text"),
    intro: text("email.intro"),
    publicUrl: text("email.public_url"),
    when: text("email.when", "weekly") as Form["when"],
    day: Number(settings["email.day"] ?? 4),
    audience: text("email.audience", "nobody") as Form["audience"],
    media: text("email.media", "both") as Form["media"],
    readyCount: text("email.ready_count", "0") as Count,
    count: text("email.count", "3") as Count,
    requestIn: text("email.request_in", "plex") as Form["requestIn"],
    overseerrUrl: text("email.overseerr_url"),
    style: text("email.style", "light") as EmailStyle,
    buttonColor: text("email.button_color"),
    imagePosition: text("email.image_position", "full") as ImagePosition,
    imageUrl: text("email.image_url"),
    requestButtonColor: text("email.request_button_color"),
    imdbLinks: settings["email.imdb_links"] !== false,
    kindLabels: settings["email.kind_labels"] === true,
    descriptions: settings["email.descriptions"] === true,
    heading: text("email.heading"),
    inboxLine: text("email.inbox_line"),
    sendCron: text("email.send_cron"),
    closing: text("email.closing"),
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
    standardWords: ["email.standard_words", form.standardWords],
    readyText: ["email.ready_text", form.readyText],
    intro: ["email.intro", form.intro],
    publicUrl: ["email.public_url", form.publicUrl],
    when: ["email.when", form.when],
    day: ["email.day", form.day],
    audience: ["email.audience", form.audience],
    media: ["email.media", form.media],
    readyCount: ["email.ready_count", Number(form.readyCount)],
    count: ["email.count", Number(form.count)],
    requestIn: ["email.request_in", form.requestIn],
    overseerrUrl: ["email.overseerr_url", form.overseerrUrl],
    style: ["email.style", form.style],
    buttonColor: ["email.button_color", form.buttonColor],
    imagePosition: ["email.image_position", form.imagePosition],
    imageUrl: ["email.image_url", form.imageUrl.trim()],
    requestButtonColor: ["email.request_button_color", form.requestButtonColor],
    imdbLinks: ["email.imdb_links", form.imdbLinks],
    kindLabels: ["email.kind_labels", form.kindLabels],
    descriptions: ["email.descriptions", form.descriptions],
    heading: ["email.heading", form.heading],
    inboxLine: ["email.inbox_line", form.inboxLine],
    sendCron: ["email.send_cron", form.sendCron],
    closing: ["email.closing", form.closing],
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
    media: form.media,
    request_in: form.requestIn,
    subject: useDebouncedValue(form.subject, 400),
    note: useDebouncedValue(form.note, 400),
    standard_words: form.standardWords,
    ready_text: useDebouncedValue(form.readyText, 400),
    intro: useDebouncedValue(form.intro, 400),
    style: form.style,
    // A colour box reports every shade the pointer passes over.
    button_color: useDebouncedValue(form.buttonColor, 400),
    image_position: form.imagePosition,
    request_button_color: useDebouncedValue(form.requestButtonColor, 400),
    imdb_links: form.imdbLinks,
    kind_labels: form.kindLabels,
    descriptions: form.descriptions,
    heading: useDebouncedValue(form.heading, 400),
    inbox_line: useDebouncedValue(form.inboxLine, 400),
    closing: useDebouncedValue(form.closing, 400),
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
      <p className="!mt-2 text-sm text-muted-foreground">
        Its time is a schedule of its own. Choose Custom to see it.
      </p>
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
      <p id="email-time-hint" className="text-sm text-muted-foreground">
        In your server’s time zone. After the night’s runs, everyone has fresh titles.
      </p>
    </Field>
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
  // With the standard words off, an empty box writes nothing, so it promises none.
  const standardIntro = form.standardWords ? shown.preview.data?.standard_intro : undefined;
  const standardReadyText = form.standardWords ? shown.preview.data?.standard_ready_text : undefined;

  const set = <K extends keyof Form>(key: K, value: Form[K]) => {
    setJustSaved(false);
    setForm((current) => ({ ...current, [key]: value }));
  };
  // Custom starts from the schedule that was chosen, and leaving it keeps its time of day when it names one.
  const setWhen = (when: Form["when"]) => {
    const time = (form.sendCron ? dailyCronTime(form.sendCron) : status.data?.send_time) ?? "06:00";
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
  const patch = changes(form, saved);
  const dirty = Object.keys(patch).length > 0;
  useReportUnsaved(dirty);
  const connected = Boolean(status.data?.connected_as);
  const reworded = [saved.fromName, saved.subject, saved.inboxLine, saved.heading, saved.note, saved.readyText, saved.intro, saved.closing].some(Boolean) || !saved.standardWords;
  const imageVersion = status.data?.image_version ?? null;
  const designed =
    saved.style !== "light" ||
    Boolean(saved.buttonColor || saved.requestButtonColor) ||
    !saved.imdbLinks ||
    saved.kindLabels ||
    saved.descriptions ||
    imageVersion !== null;
  const standardHeading = form.heading ? undefined : shown.preview.data?.heading;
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
                { value: "custom", label: "Custom" },
              ]}
              onChange={setWhen}
            />
            {(form.when === "weekly" || form.when === "fortnightly") && (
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
            {form.when === "custom" ? (
              <Field id="email-cron" label="Schedule">
                <CronInput
                  id="email-cron"
                  value={form.sendCron}
                  onChange={(cron) => set("sendCron", cron)}
                  example="tuesdays at 7pm"
                  hint="Try “tuesdays at 7pm”, or a cron like 0 19 1,15 * * for the 1st and 15th. Once a week at most."
                  refuse={(cron) => (isAtMostWeekly(cron) ? null : "An email goes once a week at most.")}
                />
              </Field>
            ) : (
              status.data && <SendTime
                cron={form.sendCron}
                standard={status.data.send_time}
                onChange={(cron) => set("sendCron", cron)}
              />
            )}
            <div className="space-y-2">
              <Segmented<Form["media"]>
                legend="Movies or shows"
                value={form.media}
                options={[
                  { value: "both", label: "Both" },
                  { value: "movie", label: "Movies" },
                  { value: "show", label: "Shows" },
                ]}
                onChange={(value) => set("media", value)}
              />
              {form.media === "both" && (
                <p className="text-sm text-muted-foreground">
                  With two or more titles, each part of the email has a movie and a show when the person has both.
                </p>
              )}
            </div>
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
                  placeholder={form.subject ? undefined : shown.preview.data?.subject}
                  aria-describedby="email-subject-hint"
                  onChange={(event) => set("subject", event.target.value)}
                />
                <p id="email-subject-hint" className="text-sm text-muted-foreground">
                  You can put these in the subject, the inbox line and the headline: {"{user}"} is each person’s name,{" "}
                  {"{title}"} their first pick, {"{titles}"} their picks (“Heat, Alien and 3 more”), {"{date}"} the day
                  it is sent (“Jan 8”) and {"{month}"} its month (“January”).
                </p>
              </Field>
              <Field id="email-inbox-line" label="Inbox line">
                <Input
                  id="email-inbox-line"
                  value={form.inboxLine}
                  maxLength={150}
                  placeholder="Optional"
                  aria-describedby="email-inbox-line-hint"
                  onChange={(event) => set("inboxLine", event.target.value)}
                />
                <p id="email-inbox-line-hint" className="text-sm text-muted-foreground">
                  What an inbox shows after the subject, like {"{titles}"}. Empty shows the start of the email.
                </p>
              </Field>
              <Field id="email-heading" label="Headline">
                <Input
                  id="email-heading"
                  value={form.heading}
                  maxLength={150}
                  placeholder={standardHeading}
                  aria-describedby="email-heading-hint"
                  onChange={(event) => set("heading", event.target.value)}
                />
                <p id="email-heading-hint" className="text-sm text-muted-foreground">
                  Takes the same names in braces as the subject.
                </p>
              </Field>
              <Field id="email-note" label="Your message">
                <FormatTextarea
                  id="email-note"
                  label="Your message"
                  value={form.note}
                  maxLength={1500}
                  placeholder="Optional"
                  onValueChange={(value) => set("note", value)}
                />
              </Field>
              <div className="space-y-1">
                <div className="flex items-center justify-between gap-4">
                  <Label htmlFor="email-standard-words">Use standard words for empty boxes</Label>
                  <Switch
                    id="email-standard-words"
                    checked={form.standardWords}
                    aria-describedby="email-standard-words-hint"
                    onCheckedChange={(on) => set("standardWords", on)}
                  />
                </div>
                <p id="email-standard-words-hint" className="text-sm text-muted-foreground">
                  Off leaves those lines out, including the opening line that counts the titles.
                </p>
              </div>
              {form.readyCount !== "0" && (
                <Field id="email-ready-text" label="How to watch">
                  <FormatTextarea
                    id="email-ready-text"
                    label="How to watch"
                    value={form.readyText}
                    maxLength={600}
                    placeholder={standardReadyText}
                    aria-describedby="email-ready-text-hint"
                    onValueChange={(value) => set("readyText", value)}
                  />
                  <p id="email-ready-text-hint" className="text-sm text-muted-foreground">
                    Shown above the titles ready to watch.{form.standardWords && " Clear the box for the standard words."}
                  </p>
                </Field>
              )}
              {form.count !== "0" && (
                <Field id="email-intro" label="How to ask">
                  <FormatTextarea
                    id="email-intro"
                    label="How to ask"
                    className="min-h-28"
                    value={form.intro}
                    maxLength={600}
                    placeholder={standardIntro}
                    aria-describedby={form.intro ? "email-intro-hint" : undefined}
                    onValueChange={(value) => set("intro", value)}
                  />
                  {form.intro ? (
                    <p id="email-intro-hint" className="text-sm text-muted-foreground">
                      These stay as you wrote them if you change how people request.
                      {form.standardWords && " Clear the box for the standard words."}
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
              <Field id="email-closing" label="Closing line">
                <FormatTextarea
                  id="email-closing"
                  label="Closing line"
                  value={form.closing}
                  maxLength={1500}
                  placeholder="Optional"
                  aria-describedby="email-closing-hint"
                  onValueChange={(value) => set("closing", value)}
                />
                <p id="email-closing-hint" className="text-sm text-muted-foreground">
                  Shown under the titles, above the line about stopping the emails.
                </p>
              </Field>
            </div>
          </SettingDisclosure>
          <SettingDisclosure title="Change the design" value={designed ? "Your design" : "Standard"} defaultOpen={designed}>
            <EmailDesign
              style={form.style}
              buttonColor={form.buttonColor}
              imageVersion={imageVersion}
              imagePosition={form.imagePosition}
              imageUrl={form.imageUrl}
              requestButtonColor={form.requestButtonColor}
              imdbLinks={form.imdbLinks}
              kindLabels={form.kindLabels}
              descriptions={form.descriptions}
              onStyle={(value) => set("style", value)}
              onButtonColor={(value) => set("buttonColor", value)}
              onImagePosition={(value) => set("imagePosition", value)}
              onImageUrl={(value) => set("imageUrl", value)}
              onRequestButtonColor={(value) => set("requestButtonColor", value)}
              onImdbLinks={(value) => set("imdbLinks", value)}
              onKindLabels={(value) => set("kindLabels", value)}
              onDescriptions={(value) => set("descriptions", value)}
            />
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
