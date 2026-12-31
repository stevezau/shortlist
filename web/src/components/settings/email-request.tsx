import { ChoiceCard } from "@/components/ai/choice-card";
import { FormatTextarea } from "@/components/fields/format-textarea";
import { Field } from "@/components/settings/email-account";
import { EMAIL_NAMES, type Form, type SetRequestField } from "@/components/settings/email-form";
import { EmailNamesLink, NameButtons } from "@/components/settings/email-names";
import { PreviewFrame } from "@/components/settings/email-preview";
import { EmailTemplate } from "@/components/settings/email-template";
import type { PreviewChoice, useRequestPreview } from "@/components/settings/use-email-preview";
import type { EmailTemplateState } from "@/components/settings/use-email-template";
import { useNameInsert } from "@/components/settings/use-name-insert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { TabPanel, Tabs } from "@/components/ui/tabs";
import { useSendRequestEmailDraft } from "@/lib/queries";
import type { EmailStatus, RequestEmailKind, Settings } from "@/lib/types";

export type RequestTab = "words" | "look";

const TABS: { value: RequestTab; label: string }[] = [
  { value: "words", label: "Words" },
  { value: "look", label: "Look" },
];

const NAMES = [
  ["{user}", "their name"],
  ["{title}", "the title"],
  ["{titles}", "all of them"],
  ["{date}", "Jan 1"],
  ["{month}", "January"],
] as const;

type RequestShown = ReturnType<typeof useRequestPreview>;

function Words({
  kind,
  form,
  set,
  preview,
}: {
  kind: RequestEmailKind;
  form: Form;
  set: SetRequestField;
  preview: RequestShown["preview"]["data"];
}) {
  const words = form[kind];
  const id = (box: string) => `email-${kind}-${box}`;
  const says = kind === "asked" ? "What happens next" : "What it says";
  const names = useNameInsert(
    {
      [id("subject")]: ["subject", 150],
      [id("heading")]: ["heading", 150],
      [id("note")]: ["note", 1500],
      [id("text")]: ["text", 600],
      [id("closing")]: ["closing", 1500],
    },
    id("subject"),
    set,
  );
  return (
    <div className="divide-y" onFocus={names.onFocus}>
      <NameButtons names={NAMES} hintId={id("names-hint")} hint="Names you can use" onInsert={names.insert} />
      <EmailNamesLink />
      <div className="space-y-4 p-4 sm:px-5">
        <Field id={id("subject")} label="Subject">
          <Input
            id={id("subject")}
            value={words.subject}
            maxLength={150}
            placeholder={preview?.standard_subject}
            aria-describedby={id("names-hint")}
            onChange={(event) => set("subject", event.target.value)}
          />
        </Field>
        <Field id={id("heading")} label="Headline">
          <Input
            id={id("heading")}
            value={words.heading}
            maxLength={150}
            placeholder={preview?.standard_heading}
            onChange={(event) => set("heading", event.target.value)}
          />
        </Field>
        <Field id={id("note")} label="Your message">
          <FormatTextarea
            id={id("note")}
            label="Your message"
            value={words.note}
            maxLength={1500}
            placeholder="Optional"
            onValueChange={(value) => set("note", value)}
          />
        </Field>
        <Field id={id("text")} label={says}>
          <FormatTextarea
            id={id("text")}
            label={says}
            value={words.text}
            maxLength={600}
            placeholder={preview?.standard_text}
            onValueChange={(value) => set("text", value)}
          />
        </Field>
        {kind === "arrived" && (
          <Field id={id("button")} label="Button">
            <Input
              id={id("button")}
              value={words.button}
              maxLength={60}
              placeholder={preview?.standard_button}
              onChange={(event) => set("button", event.target.value)}
            />
          </Field>
        )}
        <Field id={id("closing")} label="Closing line">
          <FormatTextarea
            id={id("closing")}
            label="Closing line"
            value={words.closing}
            maxLength={1500}
            placeholder="Optional"
            onValueChange={(value) => set("closing", value)}
          />
        </Field>
      </div>
    </div>
  );
}

function Look({
  kind,
  settings,
  form,
  template,
  shown,
}: {
  kind: RequestEmailKind;
  settings: Settings;
  form: Form;
  template: EmailTemplateState;
  shown: RequestShown;
}) {
  const words = form[kind];
  const busy = template.ask.isPending;
  return (
    <div className="divide-y">
      <div
        role="radiogroup"
        aria-label="Design"
        className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,14rem),1fr))] gap-3 p-4 sm:px-5"
      >
        <ChoiceCard
          name={`email-${kind}-design`}
          title="Standard"
          description="The picks email’s style, colours and image"
          checked={words.templateMode === "standard"}
          onChoose={() => template.choose("standard")}
        />
        <ChoiceCard
          name={`email-${kind}-design`}
          title="Own template"
          description="Change anything, with AI or by hand"
          checked={words.templateMode === "own"}
          onChoose={() => template.choose("own")}
        />
      </div>
      {words.templateMode === "standard" ? (
        <p className="p-4 text-sm text-muted-foreground sm:px-5">
          To change the style, colours or image for all three emails, choose{" "}
          <strong className="text-foreground">Picks</strong> above, then{" "}
          <strong className="text-foreground">Look</strong>.
        </p>
      ) : (
        <div>
          <div role="group" aria-labelledby={`email-${kind}-start`} className="space-y-2 px-4 pt-4 sm:px-5">
            <p id={`email-${kind}-start`} className="text-sm font-medium">
              Start from
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={!template.info.data || template.info.isPlaceholderData || busy}
                onClick={template.startAgain}
              >
                Standard
              </Button>
              {form.template && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={busy}
                  onClick={() => template.startFrom(form.template)}
                >
                  Your picks template
                </Button>
              )}
            </div>
          </div>
          <EmailTemplate
            kind={kind}
            settings={settings}
            source={words.template}
            template={template}
            problem={shown.mistake}
            stopLineAdded={shown.preview.data?.stop_line_added ?? false}
          />
        </div>
      )}
    </div>
  );
}

/** The Words and Look tabs of the "asked" or "arrived" email. */
export function EmailRequest({
  kind,
  tab,
  onTab,
  settings,
  form,
  set,
  template,
  shown,
}: {
  kind: RequestEmailKind;
  tab: RequestTab;
  onTab: (tab: RequestTab) => void;
  settings: Settings;
  form: Form;
  set: SetRequestField;
  template: EmailTemplateState;
  shown: RequestShown;
}) {
  const id = `email-${kind}`;
  return (
    <>
      <Tabs<RequestTab>
        id={id}
        ariaLabel={`${EMAIL_NAMES[kind]} settings`}
        value={tab}
        onChange={onTab}
        options={TABS}
        className="px-2 pt-1"
      />
      <TabPanel id={id} value="words" hidden={tab !== "words"}>
        <Words kind={kind} form={form} set={set} preview={shown.preview.data} />
      </TabPanel>
      <TabPanel id={id} value="look" hidden={tab !== "look"}>
        <Look kind={kind} settings={settings} form={form} template={template} shown={shown} />
      </TabPanel>
    </>
  );
}

/** The "asked" or "arrived" email beside its form. */
export function RequestPreview({
  status,
  previewFor,
  fromName,
  shown,
}: {
  status: EmailStatus;
  previewFor: PreviewChoice;
  fromName: string;
  shown: RequestShown;
}) {
  const test = useSendRequestEmailDraft();
  return (
    <PreviewFrame
      status={status}
      previewFor={previewFor}
      shown={shown}
      fromName={fromName}
      test={test}
      onSend={(userId) => test.mutate({ userId, draft: shown.live })}
    />
  );
}
