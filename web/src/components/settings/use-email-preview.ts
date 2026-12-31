import { useState } from "react";

import type { Form } from "@/components/settings/email-form";
import { cannotGet, wantsEmail } from "@/lib/email-audience";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";
import { useEmailPreview, useRequestEmailPreview } from "@/lib/queries";
import type {
  EmailDraft,
  EmailPreview,
  EmailRequestDraft,
  EmailRequestPreview,
  EmailStatus,
  EmailTemplateProblem,
  RequestEmailKind,
} from "@/lib/types";

type EmailPerson = EmailStatus["people"][number];

/** How wide the preview draws the email. */
export type PreviewWidth = "computer" | "phone";

/** Who the previews are for and how wide they are drawn, which stay as the owner moves between the emails. */
export function usePreviewChoice(status: EmailStatus | undefined, audience: Form["audience"]) {
  const [chosenId, setChosenId] = useState<number | null>(null);
  const [width, setWidth] = useState<PreviewWidth>("computer");
  const candidates = status?.people.filter((person) => !person.restricted) ?? [];
  const person =
    candidates.find((entry) => entry.user_id === chosenId) ??
    candidates.find(
      (entry) => !cannotGet(entry, status?.addresses_read ?? false) && wantsEmail(audience, entry.chosen),
    ) ??
    candidates.find((entry) => entry.chosen === true) ??
    candidates.find((entry) => entry.chosen !== false) ??
    candidates[0];
  return { candidates, person, choose: setChosenId, width, setWidth };
}

export type PreviewChoice = ReturnType<typeof usePreviewChoice>;

/** What a preview answer says about the owner's own template. */
interface Drawn {
  template_problem: EmailTemplateProblem | null;
}

/** The email to show for a preview answer, and what is wrong with the owner's template. */
function useDrawnEmail<T extends Drawn>({
  own,
  stale,
  preview,
  userId,
}: {
  own: boolean;
  /** The box holds something the preview has not been asked about yet. */
  stale: boolean;
  preview: { data: T | undefined; isError: boolean; isPlaceholderData: boolean };
  userId: number | undefined;
}) {
  const problem = own ? (preview.data?.template_problem ?? null) : null;
  // A mistake a save would be refused for, and a template that only this person's titles can't fill in.
  const mistake = problem?.refused ? problem : null;
  const unfilled = problem && !problem.refused && !preview.isPlaceholderData ? problem : null;
  // Whether the check has yet to see what is in the box. With nobody to preview for, or no preview, the save checks.
  const checking =
    own && userId !== undefined && !preview.isError && (stale || !preview.data || preview.isPlaceholderData);
  // This person's last email drawn from their own template, shown while the template has a mistake.
  const [good, setGood] = useState<{ userId: number; email: T } | null>(null);
  if (good && userId !== undefined && good.userId !== userId) setGood(null);
  const drawn = own && !preview.data?.template_problem && !preview.isPlaceholderData;
  if (userId !== undefined && drawn && preview.data && good?.email !== preview.data) {
    setGood({ userId, email: preview.data });
  }
  const email = mistake ? (good && good.userId === userId ? good.email : undefined) : preview.data;
  return { email, mistake, unfilled, checking };
}

/** One person's picks email as the form stands now. `active` is whether to ask the server for it. */
export function usePreview(form: Form, person: EmailPerson | undefined, active: boolean) {
  // The first template goes at once, so switching to it never checks an empty one.
  const debouncedTemplate = useDebouncedValue(form.template, 400);
  const template = debouncedTemplate || form.template;
  // The form as it stands, for a test email: the preview's copy below runs a moment behind it.
  const live: EmailDraft = {
    count: Number(form.count),
    ready_count: Number(form.readyCount),
    media: form.media,
    one_of_each: form.oneOfEach,
    request_in: form.requestIn,
    subject: form.subject,
    note: form.note,
    standard_words: form.standardWords,
    ready_text: form.readyText,
    intro: form.intro,
    ready_heading: form.readyHeading,
    ready_button: form.readyButton,
    ask_heading: form.askHeading,
    ask_button: form.askButton,
    style: form.style,
    button_color: form.buttonColor,
    image_position: form.imagePosition,
    image_url: form.imageUrl.trim(),
    request_button_color: form.requestButtonColor,
    imdb_links: form.imdbLinks,
    kind_labels: form.kindLabels,
    descriptions: form.descriptions,
    reasons: form.reasons,
    genres: form.genres,
    heading: form.heading,
    inbox_line: form.inboxLine,
    closing: form.closing,
    from_name: form.fromName,
    public_url: form.publicUrl.trim(),
    template_mode: form.templateMode,
    template: form.template,
  };
  const draft: EmailDraft = {
    ...live,
    subject: useDebouncedValue(live.subject, 400),
    note: useDebouncedValue(live.note, 400),
    ready_text: useDebouncedValue(live.ready_text, 400),
    intro: useDebouncedValue(live.intro, 400),
    ready_heading: useDebouncedValue(live.ready_heading, 400),
    ready_button: useDebouncedValue(live.ready_button, 400),
    ask_heading: useDebouncedValue(live.ask_heading, 400),
    ask_button: useDebouncedValue(live.ask_button, 400),
    // A colour box reports every shade the pointer passes over.
    button_color: useDebouncedValue(live.button_color, 400),
    image_url: useDebouncedValue(live.image_url, 400),
    request_button_color: useDebouncedValue(live.request_button_color, 400),
    heading: useDebouncedValue(live.heading, 400),
    inbox_line: useDebouncedValue(live.inbox_line, 400),
    closing: useDebouncedValue(live.closing, 400),
    from_name: useDebouncedValue(live.from_name, 400),
    public_url: useDebouncedValue(live.public_url, 400),
    template,
  };
  const preview = useEmailPreview(person?.user_id ?? null, draft, active);

  const drawn = useDrawnEmail<EmailPreview>({
    own: form.templateMode === "own",
    stale: template !== form.template,
    preview,
    userId: person?.user_id,
  });
  return { preview, live, ...drawn };
}

/** One person's "asked" or "arrived" email as the form stands now. */
export function useRequestPreview(kind: RequestEmailKind, form: Form, person: EmailPerson | undefined, active: boolean) {
  const words = form[kind];
  // The first template goes at once, so switching to it never checks an empty one.
  const debouncedTemplate = useDebouncedValue(words.template, 400);
  const template = debouncedTemplate || words.template;
  // The form as it stands, for a test email: the preview's copy below runs a moment behind it.
  const live: EmailRequestDraft = {
    email: kind,
    own: {
      subject: words.subject,
      heading: words.heading,
      note: words.note,
      text: words.text,
      closing: words.closing,
      template_mode: words.templateMode,
      template: words.template,
      ...(kind === "arrived" && { button: words.button }),
    },
    ready_button: form.readyButton,
    style: form.style,
    button_color: form.buttonColor,
    image_position: form.imagePosition,
    image_url: form.imageUrl.trim(),
    imdb_links: form.imdbLinks,
    genres: form.genres,
    from_name: form.fromName,
    public_url: form.publicUrl.trim(),
    on_ready: form.arrived.on,
  };
  const subject = useDebouncedValue(words.subject, 400);
  const heading = useDebouncedValue(words.heading, 400);
  const note = useDebouncedValue(words.note, 400);
  const text = useDebouncedValue(words.text, 400);
  const closing = useDebouncedValue(words.closing, 400);
  const button = useDebouncedValue(words.button, 400);
  const draft: EmailRequestDraft = {
    ...live,
    own: { ...live.own, subject, heading, note, text, closing, template, ...(kind === "arrived" && { button }) },
    ready_button: useDebouncedValue(live.ready_button, 400),
    button_color: useDebouncedValue(live.button_color, 400),
    image_url: useDebouncedValue(live.image_url, 400),
    from_name: useDebouncedValue(live.from_name, 400),
    public_url: useDebouncedValue(live.public_url, 400),
  };
  const preview = useRequestEmailPreview(person?.user_id ?? null, draft, active);
  const drawn = useDrawnEmail<EmailRequestPreview>({
    own: words.templateMode === "own",
    stale: template !== words.template,
    preview,
    userId: person?.user_id,
  });
  return { preview, live, ...drawn };
}
