import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useLocation } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { SavedIndicator } from "@/components/saved-indicator";
import { Segmented } from "@/components/fields/segmented";
import { EmailContents } from "@/components/settings/email-contents";
import { EmailDesign } from "@/components/settings/email-design";
import { changes, type Form, formFrom, named, type SetField } from "@/components/settings/email-form";
import { Preview } from "@/components/settings/email-preview";
import { EmailSendNow } from "@/components/settings/email-send-now";
import { EmailSending } from "@/components/settings/email-sending";
import { EmailTemplate } from "@/components/settings/email-template";
import { EmailWords } from "@/components/settings/email-words";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { resolveSettingsAnchor } from "@/components/settings/sections";
import { useReportUnsaved } from "@/components/settings/unsaved";
import { usePreview } from "@/components/settings/use-email-preview";
import { useEmailTemplate } from "@/components/settings/use-email-template";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { TabPanel, Tabs } from "@/components/ui/tabs";
import { cannotGet, wantsEmail } from "@/lib/email-audience";
import { people } from "@/lib/format";
import { queryKeys, useEmailStatus, useSaveSettings } from "@/lib/queries";
import { emailSetup, findMissingSetup } from "@/lib/requests/watchlist-setup";
import type { EmailStatus, Settings } from "@/lib/types";
import { cn } from "@/lib/utils";
import { wallClock } from "@/lib/when";

type Tab = "in" | "words" | "look" | "send";
const TABS: { value: Tab; label: string }[] = [
  { value: "in", label: "What’s in it" },
  { value: "words", label: "Words" },
  { value: "look", label: "Look" },
  { value: "send", label: "Sending" },
];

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

/** Settings, Requests, Email: the switch, the four tabs of the form, and what one person would see. */
export function EmailSection({ settings }: { settings: Settings }) {
  const { pathname, hash } = useLocation();
  const [saved, setSavedForm] = useState(() => formFrom(settings));
  const [form, setForm] = useState(saved);
  const [justSaved, setJustSaved] = useState(false);
  const [revision, setRevision] = useState(0);
  const [tab, setTab] = useState<Tab | null>(null);
  // Below `xl` there is room for one of the two.
  const [side, setSide] = useState<"settings" | "preview">("settings");
  const save = useSaveSettings();
  const queryClient = useQueryClient();
  // Read only while this page is showing: it asks plex.tv for addresses, and every page stays mounted.
  const showing = pathname.startsWith("/settings/requests") && resolveSettingsAnchor(hash.slice(1))?.page === "email";
  const status = useEmailStatus(showing);
  const connected = Boolean(status.data?.connected_as);
  // Chosen once, so connecting an account does not move the owner off the tab they did it on.
  if (tab === null && (status.data || status.isError)) setTab(connected ? "in" : "send");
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

  const set: SetField = (key, value) => {
    setJustSaved(false);
    setForm((current) => ({ ...current, [key]: value }));
  };
  const template = useEmailTemplate(form, set, showing);
  const patch = changes(form, saved);
  // Only a save that sends the owner's template, or switches to it, waits on the template.
  const sendsTemplate = "email.template" in patch || "email.template_mode" in patch;
  const blocked = sendsTemplate && (shown.mistake !== null || shown.checking);
  const unsaved = Object.keys(patch).length;
  const dirty = unsaved > 0;
  // A template written and then left behind the Standard look is not saved, though nothing here can save it.
  const draftLeft = form.template !== saved.template && form.template !== template.filled;
  useReportUnsaved(dirty || draftLeft);
  // Disconnecting switches the email off on the server, so the form must not still show it on.
  const switchedOff = () => {
    setSavedForm((current) => ({ ...current, enabled: false }));
    setForm((current) => ({ ...current, enabled: false }));
  };
  // A new or removed image drops the web address on the server, which named the old one.
  const imageChanged = () => {
    setSavedForm((current) => ({ ...current, imageUrl: "" }));
    setForm((current) => ({ ...current, imageUrl: "" }));
    void queryClient.invalidateQueries({ queryKey: queryKeys.settings });
  };
  const discard = () => {
    setForm(saved);
    setRevision((current) => current + 1);
    save.reset();
    template.reset();
  };
  const submit = () =>
    save.mutate(patch, {
      onSuccess: (stored) => {
        // The server trims addresses copied from the browser's address bar.
        const { publicUrl, overseerrUrl } = formFrom(stored);
        // A template left out of the save, behind the Standard look, is still unsaved.
        const sentTemplate = "email.template" in patch ? form.template : saved.template;
        setSavedForm({ ...form, publicUrl, overseerrUrl, template: sentTemplate });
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

      <SettingsPanel className="flex flex-wrap items-center gap-x-4 gap-y-3 divide-y-0 p-4 sm:px-5">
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
            status.data && (
              <p className="text-sm text-muted-foreground">
                {connected ? sendingLine(status.data, form, saved) : "Connect an account first."}
              </p>
            )
          )}
        </div>
        {status.data && connected && <EmailSendNow status={status.data} disabled={dirty} />}
      </SettingsPanel>

      <div className="xl:hidden">
        <Segmented<"settings" | "preview">
          ariaLabel="Settings or preview"
          value={side}
          options={[
            { value: "settings", label: "Settings" },
            { value: "preview", label: "Preview" },
          ]}
          onChange={setSide}
        />
      </div>

      <div className="grid gap-6 xl:grid-cols-2 xl:items-start">
        <SettingsPanel className={cn("min-w-0 divide-y-0", side === "preview" && "hidden xl:block")}>
          {tab === null ? (
            // Nothing is read while another settings page is showing, so nothing is loading then.
            status.isLoading && (
              <div className="p-4 sm:px-5">
                <Skeleton className="h-40 w-full" />
              </div>
            )
          ) : (
            <>
              <Tabs<Tab>
                id="email"
                ariaLabel="Email settings"
                value={tab}
                onChange={setTab}
                options={TABS}
                className="px-2 pt-1"
              />
              {/* All mounted, so nothing typed or half chosen is lost between them. */}
              <TabPanel id="email" value="in" hidden={tab !== "in"}>
                <EmailContents form={form} set={set} />
              </TabPanel>
              <TabPanel id="email" value="words" hidden={tab !== "words"}>
                <EmailWords
                  form={form}
                  set={set}
                  preview={shown.preview.data}
                  senderName={status.data?.default_sender_name}
                />
              </TabPanel>
              <TabPanel id="email" value="look" hidden={tab !== "look"}>
                <EmailDesign
                  form={form}
                  set={set}
                  imageVersion={status.data?.image_version ?? null}
                  onImageChanged={imageChanged}
                  onMode={template.choose}
                  own={
                    <EmailTemplate
                      settings={settings}
                      form={form}
                      template={template}
                      problem={shown.mistake}
                      stopLineAdded={shown.preview.data?.stop_line_added ?? false}
                    />
                  }
                />
              </TabPanel>
              <TabPanel id="email" value="send" hidden={tab !== "send"}>
                <EmailSending
                  form={form}
                  set={set}
                  settings={settings}
                  status={status}
                  dirty={dirty}
                  onDisconnected={switchedOff}
                  revision={revision}
                />
              </TabPanel>
            </>
          )}
        </SettingsPanel>

        <div className={cn("min-w-0", side === "settings" && "hidden xl:block")}>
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
      </div>

      {(dirty || save.isError) && (
        <div className="sticky bottom-0 z-10 space-y-2 border-t bg-background py-3">
          {save.isError && (
            <MutationAlert
              error={named(save.error)}
              fallback="Couldn’t save. Nothing changed."
              onRetry={submit}
              retryDisabled={blocked}
            />
          )}
          {dirty && (
            <div className="flex flex-wrap items-center justify-end gap-2">
              <p role="status" className="flex-1 basis-32 text-sm text-muted-foreground">
                {sendsTemplate && shown.mistake
                  ? "Fix the template before you save."
                  : `${unsaved} ${unsaved === 1 ? "change" : "changes"} not saved`}
              </p>
              <Button type="button" variant="ghost" onClick={discard} disabled={save.isPending}>
                Discard
              </Button>
              <Button type="button" onClick={submit} disabled={save.isPending || blocked}>
                Save email
              </Button>
            </div>
          )}
        </div>
      )}
      <SavedIndicator show={justSaved && !dirty} />
    </SettingsSection>
  );
}
