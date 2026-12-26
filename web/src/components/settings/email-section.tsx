import { useState } from "react";
import { Link, useParams } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { SavedIndicator } from "@/components/saved-indicator";
import { Segmented } from "@/components/fields/segmented";
import { SettingsPanel } from "@/components/settings/section-layout";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { SecretInput } from "@/components/ui/secret-input";
import { Select } from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { REDACTED } from "@/lib/constants";
import { useEmailPreview, useEmailStatus, useSaveSettings, useSendEmailTest } from "@/lib/queries";
import type { EmailPreview, EmailStatus, Settings } from "@/lib/types";

const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

interface Form {
  enabled: boolean;
  server: string;
  port: string;
  security: "starttls" | "tls" | "none";
  username: string;
  password: string;
  fromName: string;
  fromAddress: string;
  when: "weekly" | "monthly";
  day: number;
  audience: "nobody" | "chosen" | "everyone";
  count: "3" | "5" | "8";
}

function formFrom(settings: Settings): Form {
  const text = (key: string, fallback = "") => String(settings[key] ?? fallback);
  return {
    enabled: settings["email.enabled"] === true,
    server: text("email.server"),
    port: text("email.port", "587"),
    security: text("email.security", "starttls") as Form["security"],
    username: text("email.username"),
    password: text("email.password"),
    fromName: text("email.from_name"),
    fromAddress: text("email.from_address"),
    when: text("email.when", "weekly") as Form["when"],
    day: Number(settings["email.day"] ?? 4),
    audience: text("email.audience", "nobody") as Form["audience"],
    count: text("email.count", "3") as Form["count"],
  };
}

function changes(form: Form, saved: Form): Settings {
  const keys: Record<keyof Form, [string, unknown]> = {
    enabled: ["email.enabled", form.enabled],
    server: ["email.server", form.server.trim()],
    port: ["email.port", Number(form.port)],
    security: ["email.security", form.security],
    username: ["email.username", form.username],
    password: ["email.password", form.password],
    fromName: ["email.from_name", form.fromName],
    fromAddress: ["email.from_address", form.fromAddress.trim()],
    when: ["email.when", form.when],
    day: ["email.day", form.day],
    audience: ["email.audience", form.audience],
    count: ["email.count", Number(form.count)],
  };
  return Object.fromEntries(
    (Object.keys(keys) as (keyof Form)[]).filter((key) => form[key] !== saved[key]).map((key) => keys[key]),
  ) as Settings;
}

function Field({ id, label, children }: { id: string; label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-2">
      <Label htmlFor={id}>{label}</Label>
      {children}
    </div>
  );
}

/** Who can't get it, in words: names only, never an address. */
function Skipped({ status }: { status: EmailStatus }) {
  const noAddress = status.addresses_read ? status.people.filter((person) => !person.address) : [];
  const restricted = status.people.filter((person) => person.restricted);
  const off = status.people.filter((person) => person.chosen === false);
  return (
    <>
      {!status.addresses_read && (
        <p className="text-sm text-warning">Couldn’t read email addresses from plex.tv just now.</p>
      )}
      {noAddress.length > 0 && (
        <p className="text-sm text-muted-foreground">
          No email address on their Plex account: {noAddress.map((person) => person.name).join(", ")}.
        </p>
      )}
      {off.length > 0 && (
        <p className="text-sm text-muted-foreground">Switched off: {off.map((person) => person.name).join(", ")}.</p>
      )}
      {restricted.length > 0 && (
        <p className="text-sm text-muted-foreground">
          These accounts are limited by age rating on Plex and get nothing, because missing titles carry no age rating:{" "}
          {restricted.map((person) => person.name).join(", ")}.
        </p>
      )}
    </>
  );
}

function PreviewCard({ preview }: { preview: EmailPreview }) {
  return (
    <div className="space-y-4 break-words rounded-xl bg-white p-5 text-[#1a1a1e] sm:p-7">
      <p className="text-xl font-semibold">{preview.heading}</p>
      <p className="text-[15px] leading-6 text-[#55555c]">{preview.intro}</p>
      {preview.titles.length === 0 ? (
        <p className="border-t border-[#e2e2e6] pt-4 text-[15px] text-[#55555c]">
          Nothing to offer them yet, so they would get no email.
        </p>
      ) : (
        <ul>
          {preview.titles.map((title) => (
            <li key={`${title.media}-${title.title}-${title.year}`} className="flex gap-4 border-t border-[#e2e2e6] py-4">
              {title.poster_url ? (
                <img src={title.poster_url} alt="" width={64} height={96} className="h-24 w-16 shrink-0 rounded-md" />
              ) : (
                <div className="h-24 w-16 shrink-0 rounded-md bg-[#d8d8de]" />
              )}
              <div className="min-w-0 space-y-2">
                <p className="font-semibold">{title.year ? `${title.title} (${title.year})` : title.title}</p>
                <p className="text-[15px] leading-6 text-[#55555c]">{title.reason}</p>
                <span className="inline-block rounded-lg bg-[#f5b722] px-4 py-2 text-[15px] font-semibold">
                  {preview.button}
                </span>
              </div>
            </li>
          ))}
        </ul>
      )}
      <p className="border-t border-[#e2e2e6] pt-3 text-sm text-[#55555c]">{preview.footer}</p>
    </div>
  );
}

function Preview({ status, count }: { status: EmailStatus; count: number }) {
  const [chosenId, setChosenId] = useState<number | null>(null);
  const candidates = status.people.filter((person) => !person.restricted);
  const person =
    candidates.find((entry) => entry.user_id === chosenId) ?? candidates.find((entry) => entry.chosen === true) ??
    candidates.find((entry) => entry.chosen !== false) ??
    candidates[0];
  const preview = useEmailPreview(person?.user_id ?? null, count);
  if (!person) return <p className="text-sm text-muted-foreground">Switch somebody on under Users to see a preview.</p>;
  return (
    <section aria-labelledby="email-preview-heading" className="min-w-0 space-y-3">
      <h2 id="email-preview-heading" className="text-lg font-semibold tracking-tight">
        What {person.name} gets
      </h2>
      {candidates.length > 1 && (
        <Field id="email-preview-person" label="Preview for">
          <Select
            id="email-preview-person"
            value={person.user_id}
            onChange={(event) => setChosenId(Number(event.target.value))}
          >
            {candidates.map((entry) => (
              <option key={entry.user_id} value={entry.user_id}>
                {entry.name}
              </option>
            ))}
          </Select>
        </Field>
      )}
      {preview.data ? <PreviewCard preview={preview.data} /> : null}
      {preview.isError && <MutationAlert error={preview.error} fallback="Couldn’t build the preview." />}
      <p className="text-sm text-muted-foreground">
        With an AI provider set, it picks the titles and words the reasons. It is told what they watched lately, never
        who they are.
      </p>
    </section>
  );
}

/** Settings, Email: the mail server, when it goes, who gets it, and what one person would see. */
export function EmailSection({ settings }: { settings: Settings }) {
  const { tab } = useParams();
  const [saved, setSavedForm] = useState(() => formFrom(settings));
  const [form, setForm] = useState(saved);
  const [justSaved, setJustSaved] = useState(false);
  const save = useSaveSettings();
  const test = useSendEmailTest();
  // Read only while this tab is showing: it asks plex.tv for addresses, and every tab stays mounted.
  const status = useEmailStatus(tab === "email");

  const set = <K extends keyof Form>(key: K, value: Form[K]) => {
    setJustSaved(false);
    setForm((current) => ({ ...current, [key]: value }));
  };
  const patch = changes(form, saved);
  const dirty = Object.keys(patch).length > 0;
  const watchlistOff = status.data?.watchlist_mode === "off";
  const chosen = status.data?.people.filter((person) => person.chosen === true).length ?? 0;

  const submit = () =>
    save.mutate(patch, {
      onSuccess: () => {
        const next = { ...form, password: form.password ? REDACTED : "" };
        setSavedForm(next);
        setForm(next);
        setJustSaved(true);
      },
    });

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-start sm:justify-between">
        <p className="max-w-prose text-sm text-muted-foreground">
          Send people a few titles they’d like that aren’t on your server.
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <SavedIndicator show={justSaved} />
          <Button variant="outline" onClick={() => test.mutate()} disabled={dirty || test.isPending}>
            {test.isPending ? "Sending…" : "Send a test to me"}
          </Button>
          <Button onClick={submit} disabled={!dirty || save.isPending}>
            Save changes
          </Button>
        </div>
      </div>
      {save.isError && <MutationAlert error={save.error} fallback="Couldn’t save. Nothing changed." onRetry={submit} />}
      {test.data && (
        <p role="status" className={test.data.ok ? "text-sm text-success" : "text-sm text-destructive-text"}>
          {test.data.message}
        </p>
      )}
      {test.isError && <MutationAlert error={test.error} fallback="Couldn’t send the test." />}
      {status.data?.safe_mode && <p className="text-sm text-warning">Safe mode is on, so no email is sent.</p>}

      <div className="grid gap-6 lg:grid-cols-2 lg:items-start">
        <SettingsPanel className="min-w-0">
          <div className="flex items-start justify-between gap-4 p-4 sm:px-6">
            <div className="space-y-0.5">
              <Label htmlFor="email-enabled">Send the email</Label>
              <p className="text-sm text-muted-foreground">
                {watchlistOff ? (
                  <>
                    <Link to="/settings/requests#requests" className="underline underline-offset-4">
                      Turn on Send Watchlist titles first
                    </Link>
                  </>
                ) : (
                  "Off until you turn it on."
                )}
              </p>
            </div>
            <Switch
              id="email-enabled"
              checked={form.enabled}
              disabled={watchlistOff && !form.enabled}
              onCheckedChange={(on) => set("enabled", on)}
            />
          </div>

          <div className="space-y-5 p-4 sm:px-6">
            <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_7rem]">
              <Field id="email-server" label="Mail server">
                <Input
                  id="email-server"
                  value={form.server}
                  placeholder="smtp.example.com"
                  onChange={(event) => set("server", event.target.value)}
                />
              </Field>
              <Field id="email-port" label="Port">
                <Input
                  id="email-port"
                  inputMode="numeric"
                  value={form.port}
                  onChange={(event) => set("port", event.target.value.replace(/\D/g, ""))}
                />
              </Field>
            </div>
            <div className="space-y-2">
              <Segmented<Form["security"]>
                legend="Encryption"
                value={form.security}
                options={[
                  { value: "starttls", label: "STARTTLS" },
                  { value: "tls", label: "TLS" },
                  { value: "none", label: "None" },
                ]}
                onChange={(value) => set("security", value)}
              />
              {form.security === "none" && (
                <p className="text-sm text-warning">
                  The password and every address travel unencrypted. Only use this for a mail server on your own network.
                </p>
              )}
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field id="email-username" label="User name">
                <Input
                  id="email-username"
                  autoComplete="off"
                  value={form.username}
                  onChange={(event) => set("username", event.target.value)}
                />
              </Field>
              <Field id="email-password" label="Password">
                <SecretInput
                  id="email-password"
                  autoComplete="new-password"
                  value={form.password}
                  saved={saved.password === REDACTED}
                  onChange={(value) => set("password", value)}
                />
              </Field>
            </div>
            <Field id="email-from-name" label="From">
              <Input
                id="email-from-name"
                value={form.fromName}
                placeholder="Movies at our place"
                onChange={(event) => set("fromName", event.target.value)}
              />
            </Field>
            <Field id="email-from-address" label="From address">
              <Input
                id="email-from-address"
                type="email"
                value={form.fromAddress}
                placeholder="movies@example.com"
                onChange={(event) => set("fromAddress", event.target.value)}
              />
            </Field>
            <Segmented<Form["when"]>
              legend="When"
              value={form.when}
              options={[
                { value: "weekly", label: `Every ${DAYS[form.day]}` },
                { value: "monthly", label: "First of the month" },
              ]}
              onChange={(value) => set("when", value)}
            />
            {form.when === "weekly" && (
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
              {form.audience === "chosen" && (
                <p className="text-sm text-muted-foreground">
                  {chosen} {chosen === 1 ? "person" : "people"} chosen. Switch each one on from their page under{" "}
                  <Link to="/users" className="underline underline-offset-4">
                    Users
                  </Link>
                  . Addresses come from their Plex account.
                </p>
              )}
              {form.audience !== "nobody" && status.data && <Skipped status={status.data} />}
            </div>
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
        </SettingsPanel>

        {status.data && <Preview status={status.data} count={Number(form.count)} />}
      </div>
    </div>
  );
}
