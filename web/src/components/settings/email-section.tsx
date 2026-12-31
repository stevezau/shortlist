import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useLocation } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { SavedIndicator } from "@/components/saved-indicator";
import { Segmented } from "@/components/fields/segmented";
import { EmailChoice } from "@/components/settings/email-choice";
import { EmailContents } from "@/components/settings/email-contents";
import { EmailDesign } from "@/components/settings/email-design";
import {
  changes,
  EMAIL_NAMES,
  type EmailKind,
  type Form,
  formFrom,
  named,
  REQUEST_SWITCHES,
  type SetField,
  type SetRequestField,
} from "@/components/settings/email-form";
import { Preview } from "@/components/settings/email-preview";
import { EmailRequest, RequestPreview, type RequestTab } from "@/components/settings/email-request";
import { EmailSending } from "@/components/settings/email-sending";
import { PicksStrip, RequestStrip } from "@/components/settings/email-strip";
import { EmailTemplate } from "@/components/settings/email-template";
import { EmailWords } from "@/components/settings/email-words";
import { SettingsPanel, SettingsSection } from "@/components/settings/section-layout";
import { resolveSettingsAnchor } from "@/components/settings/sections";
import { useReportUnsaved } from "@/components/settings/unsaved";
import { usePreview, usePreviewChoice, useRequestPreview } from "@/components/settings/use-email-preview";
import { useEmailTemplate } from "@/components/settings/use-email-template";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { TabPanel, Tabs } from "@/components/ui/tabs";
import { queryKeys, useEmailStatus, useSaveSettings } from "@/lib/queries";
import { emailSetup, findMissingSetup, watchlistSetup } from "@/lib/requests/watchlist-setup";
import type { RequestEmailKind, Settings } from "@/lib/types";
import { cn } from "@/lib/utils";

type Tab = "in" | "words" | "look" | "send";
const REQUEST_KINDS = ["asked", "arrived"] as const;
const EMAIL_KINDS = ["picks", ...REQUEST_KINDS] as const;

const TABS: { value: Tab; label: string }[] = [
  { value: "in", label: "What’s in it" },
  { value: "words", label: "Words" },
  { value: "look", label: "Look" },
  { value: "send", label: "Sending" },
];

/** Settings, Requests, Email: which of the three emails, its switch and tabs, and what one person would see. */
export function EmailSection({ settings }: { settings: Settings }) {
  const { pathname, hash } = useLocation();
  const [saved, setSavedForm] = useState(() => formFrom(settings));
  const [form, setForm] = useState(saved);
  const [justSaved, setJustSaved] = useState(false);
  const [revision, setRevision] = useState(0);
  const [tab, setTab] = useState<Tab | null>(null);
  const [kind, setKind] = useState<EmailKind>("picks");
  const [requestTabs, setRequestTabs] = useState<Record<RequestEmailKind, RequestTab>>({
    asked: "words",
    arrived: "words",
  });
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
  const sentForm = (current: Form): Form => (leftOut ? { ...current, count: "0" } : current);
  const set: SetField = (key, value) => {
    setJustSaved(false);
    setForm((current) => ({ ...current, [key]: value }));
  };
  const setRequest =
    (email: RequestEmailKind): SetRequestField =>
    (key, value) => {
      setJustSaved(false);
      setForm((current) => ({ ...current, [email]: { ...current[email], [key]: value } }));
    };
  // The Row in Plex page saves these two at once, and this page stays mounted behind it.
  const stored = {
    asked: settings[REQUEST_SWITCHES.asked] === true,
    arrived: settings[REQUEST_SWITCHES.arrived] === true,
  };
  const [seen, setSeen] = useState(stored);
  if (seen.asked !== stored.asked || seen.arrived !== stored.arrived) {
    setSeen(stored);
    for (const email of REQUEST_KINDS) {
      // Already saved from this page: a switch pressed again since then is left as it is.
      if (seen[email] === stored[email] || saved[email].on === stored[email]) continue;
      const take = (current: Form) => ({ ...current, [email]: { ...current[email], on: stored[email] } });
      setSavedForm(take);
      setForm(take);
    }
  }

  const template = useEmailTemplate(
    {
      form,
      mode: form.templateMode,
      source: form.template,
      setMode: (mode) => set("templateMode", mode),
      setSource: (source) => set("template", source),
    },
    showing,
  );
  const requestTemplate = (email: RequestEmailKind) => ({
    email,
    form,
    mode: form[email].templateMode,
    source: form[email].template,
    setMode: (mode: Form["templateMode"]) => setRequest(email)("templateMode", mode),
    setSource: (source: string) => setRequest(email)("template", source),
  });
  const templates = {
    asked: useEmailTemplate(requestTemplate("asked"), showing && kind === "asked"),
    arrived: useEmailTemplate(requestTemplate("arrived"), showing && kind === "arrived"),
  };

  const patch = changes(form, saved);
  // Only a save that sends the owner's template, or switches to it, waits on the template.
  const sendsTemplate = {
    picks: "email.template" in patch || "email.template_mode" in patch,
    asked: "email.asked_template" in patch || "email.asked_template_mode" in patch,
    arrived: "email.arrived_template" in patch || "email.arrived_template_mode" in patch,
  };
  const previewFor = usePreviewChoice(status.data, form.audience);
  // The server is asked for the email on screen, and for one whose template is about to be saved.
  const active = (email: EmailKind) => kind === email || sendsTemplate[email];
  const shown = usePreview(sentForm(form), previewFor.person, active("picks"));
  const requestShown = {
    asked: useRequestPreview("asked", form, previewFor.person, active("asked")),
    arrived: useRequestPreview("arrived", form, previewFor.person, active("arrived")),
  };
  const all = { picks: shown, ...requestShown };
  const mistaken = EMAIL_KINDS.find((email) => sendsTemplate[email] && all[email].mistake);
  const blocked = mistaken !== undefined || EMAIL_KINDS.some((email) => sendsTemplate[email] && all[email].checking);
  const unsaved = Object.keys(patch).length;
  const dirty = unsaved > 0;
  // A template written and then left behind the Standard look is not saved, though nothing here can save it.
  const draftLeft =
    (form.template !== saved.template && form.template !== template.filled) ||
    REQUEST_KINDS.some(
      (email) => form[email].template !== saved[email].template && form[email].template !== templates[email].filled,
    );
  useReportUnsaved(dirty || draftLeft);
  const connect = () => {
    setKind("picks");
    setTab("send");
    setSide("settings");
  };
  // Disconnecting switches every email off on the server, so the form must not still show one on.
  const switchedOff = () => {
    const off = (current: Form): Form => ({
      ...current,
      enabled: false,
      asked: { ...current.asked, on: false },
      arrived: { ...current.arrived, on: false },
    });
    setSavedForm(off);
    setForm(off);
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
    templates.asked.reset();
    templates.arrived.reset();
  };
  const submit = () =>
    save.mutate(patch, {
      onSuccess: (stored) => {
        // The server trims addresses copied from the browser's address bar.
        const { publicUrl, overseerrUrl } = formFrom(stored);
        // A template left out of the save, behind the Standard look, is still unsaved.
        const sentTemplate = "email.template" in patch ? form.template : saved.template;
        const request = (email: RequestEmailKind) => ({
          ...form[email],
          template: `email.${email}_template` in patch ? form[email].template : saved[email].template,
        });
        setSavedForm({
          ...form,
          publicUrl,
          overseerrUrl,
          template: sentTemplate,
          asked: request("asked"),
          arrived: request("arrived"),
        });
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
      description="Shortlist can send people three emails. Choose one to change it."
    >
      {status.data?.safe_mode && <p className="text-sm text-warning">Safe mode is on, so no email is sent.</p>}

      <EmailChoice form={form} value={kind} onChange={setKind} />

      <SettingsPanel className="flex flex-wrap items-center gap-x-4 gap-y-3 divide-y-0 p-4 sm:px-5">
        {/* Kept while another email is chosen, so what Send now said is still there. */}
        <div hidden={kind !== "picks"} className={kind === "picks" ? "contents" : undefined}>
          <PicksStrip form={form} saved={saved} set={set} status={status.data} needed={needed} dirty={dirty} />
        </div>
        {kind !== "picks" && (
          <RequestStrip
            kind={kind}
            checked={form[kind].on}
            audience={form.audience}
            status={status.data}
            needed={watchlistSetup(settings)}
            onChange={(on) => setRequest(kind)("on", on)}
            onConnect={connect}
          />
        )}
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
          {/* Always mounted: its Sending tab holds a half-typed account form. */}
          <div hidden={kind !== "picks"}>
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
                        kind="picks"
                        settings={settings}
                        source={form.template}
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
          </div>
          {kind !== "picks" && (
            <EmailRequest
              key={kind}
              kind={kind}
              tab={requestTabs[kind]}
              onTab={(next) => setRequestTabs((current) => ({ ...current, [kind]: next }))}
              settings={settings}
              form={form}
              set={setRequest(kind)}
              template={templates[kind]}
              shown={requestShown[kind]}
            />
          )}
        </SettingsPanel>

        <div className={cn("min-w-0", side === "settings" && "hidden xl:block")}>
          {status.data &&
            (kind === "picks" ? (
              <Preview
                status={status.data}
                previewFor={previewFor}
                form={sentForm(form)}
                shown={shown}
                findMissing={findMissingSetup(settings)}
                leftOut={leftOut}
              />
            ) : (
              <RequestPreview
                key={kind}
                status={status.data}
                previewFor={previewFor}
                fromName={form.fromName}
                shown={requestShown[kind]}
              />
            ))}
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
                {mistaken === "picks"
                  ? "Fix the template before you save."
                  : mistaken
                    ? `Fix the “${EMAIL_NAMES[mistaken]}” template before you save.`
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
