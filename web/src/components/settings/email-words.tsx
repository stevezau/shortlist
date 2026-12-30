import { type ReactNode, useLayoutEffect, useRef } from "react";

import { FormatTextarea } from "@/components/fields/format-textarea";
import { Field, SwitchRow } from "@/components/settings/email-account";
import type { Form, SetField } from "@/components/settings/email-form";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import type { EmailPreview } from "@/lib/types";

/** What a box may hold in braces, and what each becomes. */
const NAMES = [
  ["{user}", "their name"],
  ["{title}", "first pick"],
  ["{titles}", "their picks"],
  ["{date}", "Jan 1"],
  ["{month}", "January"],
] as const;

/** The boxes the names work in, by id, with the most each takes. */
const BOXES = {
  "email-subject": ["subject", 150],
  "email-inbox-line": ["inboxLine", 150],
  "email-heading": ["heading", 150],
  "email-note": ["note", 1500],
  "email-ready-text": ["readyText", 600],
  "email-intro": ["intro", 600],
  "email-closing": ["closing", 1500],
} as const;

type BoxId = keyof typeof BOXES;

/** The most a section title or a button holds. */
const SHORT = 60;

function Group({ id, title, children }: { id: string; title: string; children: ReactNode }) {
  return (
    <section aria-labelledby={id} className="space-y-4 p-4 sm:px-5">
      <h3 id={id} className="text-sm font-semibold">
        {title}
      </h3>
      {children}
    </section>
  );
}

/** A section title or a button's words. Its name takes the group's heading too, as both groups have one of each. */
function ShortWords({
  id,
  label,
  group,
  value,
  placeholder,
  onChange,
}: {
  id: string;
  label: string;
  /** The id of the group's heading. */
  group: string;
  value: string;
  placeholder: string | undefined;
  onChange: (value: string) => void;
}) {
  return (
    <div className="space-y-2">
      <label id={`${id}-label`} htmlFor={id} className="block text-sm font-medium">
        {label}
      </label>
      <Input
        id={id}
        value={value}
        maxLength={SHORT}
        placeholder={placeholder}
        aria-labelledby={`${id}-label ${group}`}
        onChange={(event) => onChange(event.target.value)}
      />
    </div>
  );
}

/** Settings, Email, "Words": everything the email says that the owner may word themselves. */
export function EmailWords({
  form,
  set,
  preview,
  senderName,
}: {
  form: Form;
  set: SetField;
  preview: EmailPreview | undefined;
  /** Who the email is from while the box is empty. */
  senderName: string | undefined;
}) {
  // The box last typed in, which is where a name goes. The subject until one has been.
  const last = useRef<BoxId>("email-subject");
  const cursor = useRef<{ id: BoxId; at: number } | null>(null);
  useLayoutEffect(() => {
    if (!cursor.current) return;
    const box = document.getElementById(cursor.current.id) as HTMLInputElement | HTMLTextAreaElement | null;
    box?.focus();
    box?.setSelectionRange(cursor.current.at, cursor.current.at);
    cursor.current = null;
  });

  const insert = (name: string) => {
    // A box can go, with the titles it speaks of.
    const id = document.getElementById(last.current) ? last.current : "email-subject";
    const box = document.getElementById(id) as HTMLInputElement | HTMLTextAreaElement;
    const [key, most] = BOXES[id];
    const start = box.selectionStart ?? box.value.length;
    const end = box.selectionEnd ?? start;
    const value = box.value.slice(0, start) + name + box.value.slice(end);
    if (value.length > most) return;
    cursor.current = { id, at: start + name.length };
    set(key, value);
  };

  // With the standard words off, an empty box writes nothing, so it promises none.
  const standard = (words: string | undefined) => (form.standardWords ? words : "Left out");
  // An email of one kind of title has no section title of its own, and nothing to say about how to watch.
  const both = form.readyCount !== "0" && form.count !== "0";

  return (
    <div
      className="divide-y"
      onFocus={(event) => {
        if (event.target.id in BOXES) last.current = event.target.id as BoxId;
      }}
    >
      <div className="space-y-2 p-4 sm:px-5">
        <p id="email-names-hint" className="text-sm text-muted-foreground">
          Put these in the subject, inbox line, headline or any larger box. Each person gets their own.
        </p>
        <div role="group" aria-label="Names to insert" className="flex flex-wrap gap-2">
          {NAMES.map(([name, means]) => (
            <Button key={name} type="button" variant="outline" size="sm" onClick={() => insert(name)}>
              <span className="font-mono text-xs text-chart">{name}</span> {means}
            </Button>
          ))}
        </div>
      </div>
      <Group id="email-inbox-group" title="In the inbox">
        <Field id="email-from-name" label="Sender name">
          <Input
            id="email-from-name"
            value={form.fromName}
            placeholder={senderName}
            onChange={(event) => set("fromName", event.target.value)}
          />
        </Field>
        <Field id="email-subject" label="Subject">
          <Input
            id="email-subject"
            value={form.subject}
            maxLength={BOXES["email-subject"][1]}
            placeholder={form.subject ? undefined : preview?.subject}
            aria-describedby="email-names-hint"
            onChange={(event) => set("subject", event.target.value)}
          />
        </Field>
        <Field id="email-inbox-line" label="Inbox line">
          <Input
            id="email-inbox-line"
            value={form.inboxLine}
            maxLength={BOXES["email-inbox-line"][1]}
            placeholder="The start of the email"
            aria-describedby="email-inbox-line-hint"
            onChange={(event) => set("inboxLine", event.target.value)}
          />
          <p id="email-inbox-line-hint" className="text-sm text-muted-foreground">
            What an inbox shows after the subject.
          </p>
        </Field>
      </Group>
      <Group id="email-top-group" title="At the top">
        <Field id="email-heading" label="Headline">
          <Input
            id="email-heading"
            value={form.heading}
            maxLength={BOXES["email-heading"][1]}
            placeholder={form.heading ? undefined : preview?.heading}
            onChange={(event) => set("heading", event.target.value)}
          />
        </Field>
        <Field id="email-note" label="Your message">
          <FormatTextarea
            id="email-note"
            label="Your message"
            value={form.note}
            maxLength={BOXES["email-note"][1]}
            placeholder="Optional"
            onValueChange={(value) => set("note", value)}
          />
        </Field>
      </Group>
      {form.readyCount !== "0" && (
        <Group id="email-ready-group" title="Titles ready to watch">
          <div className="grid gap-4 sm:grid-cols-2">
            <ShortWords
              id="email-ready-heading"
              label="Section title"
              group="email-ready-group"
              value={form.readyHeading}
              placeholder={both ? preview?.standard_ready_heading : "Optional"}
              onChange={(value) => set("readyHeading", value)}
            />
            <ShortWords
              id="email-ready-button"
              label="Button"
              group="email-ready-group"
              value={form.readyButton}
              placeholder={preview?.standard_ready_button}
              onChange={(value) => set("readyButton", value)}
            />
          </div>
          <Field id="email-ready-text" label="How to watch">
            <FormatTextarea
              id="email-ready-text"
              label="How to watch"
              value={form.readyText}
              maxLength={BOXES["email-ready-text"][1]}
              placeholder={both ? standard(preview?.standard_ready_text) : "Optional"}
              onValueChange={(value) => set("readyText", value)}
            />
          </Field>
        </Group>
      )}
      {form.count !== "0" && (
        <Group id="email-ask-group" title="Titles to request">
          <div className="grid gap-4 sm:grid-cols-2">
            <ShortWords
              id="email-ask-heading"
              label="Section title"
              group="email-ask-group"
              value={form.askHeading}
              placeholder={both ? preview?.standard_ask_heading : "Optional"}
              onChange={(value) => set("askHeading", value)}
            />
            <ShortWords
              id="email-ask-button"
              label="Button"
              group="email-ask-group"
              value={form.askButton}
              placeholder={preview?.standard_ask_button}
              onChange={(value) => set("askButton", value)}
            />
          </div>
          <Field id="email-intro" label="How to ask">
            <FormatTextarea
              id="email-intro"
              label="How to ask"
              className="min-h-28"
              value={form.intro}
              maxLength={BOXES["email-intro"][1]}
              placeholder={standard(preview?.standard_intro)}
              aria-describedby={form.intro ? "email-intro-hint" : undefined}
              onValueChange={(value) => set("intro", value)}
            />
            {form.intro ? (
              <p id="email-intro-hint" className="text-sm text-muted-foreground">
                These stay as you wrote them if you change how people request.
                {form.standardWords && " Clear the box for the standard words."}
              </p>
            ) : (
              form.standardWords &&
              preview?.standard_intro && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    // This button goes with the empty box, so the keyboard carries on in the box.
                    cursor.current = { id: "email-intro", at: preview.standard_intro.length };
                    set("intro", preview.standard_intro);
                  }}
                >
                  Edit these words
                </Button>
              )
            )}
          </Field>
        </Group>
      )}
      <Group id="email-end-group" title="At the end">
        <Field id="email-closing" label="Closing line">
          <FormatTextarea
            id="email-closing"
            label="Closing line"
            value={form.closing}
            maxLength={BOXES["email-closing"][1]}
            placeholder="Optional"
            onValueChange={(value) => set("closing", value)}
          />
        </Field>
      </Group>
      <div className="p-4 sm:px-5">
        <SwitchRow
          id="email-standard-words"
          label="Use standard words for empty boxes"
          hint="Off leaves out the opening line, and How to watch and How to ask while they’re empty."
          checked={form.standardWords}
          onChange={(on) => set("standardWords", on)}
        />
      </div>
    </div>
  );
}
