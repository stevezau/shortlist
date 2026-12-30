import { useState } from "react";

import type { Form } from "@/components/settings/email-form";
import { cannotGet, wantsEmail } from "@/lib/email-audience";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";
import { useEmailPreview } from "@/lib/queries";
import type { EmailDraft, EmailPreview, EmailStatus } from "@/lib/types";

/** Who the preview is for, and their email as the form stands now. */
export function usePreview(status: EmailStatus | undefined, form: Form) {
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
  const preview = useEmailPreview(person?.user_id ?? null, draft);

  const own = form.templateMode === "own";
  const problem = own ? (preview.data?.template_problem ?? null) : null;
  // A mistake a save would be refused for, and a template that only this person's titles can't fill in.
  const mistake = problem?.refused ? problem : null;
  const unfilled = problem && !problem.refused && !preview.isPlaceholderData ? problem : null;
  // Whether the check has yet to see what is in the box. With nobody to preview for, or no preview, the save checks.
  const checking =
    own && Boolean(person) && !preview.isError && (template !== form.template || !preview.data || preview.isPlaceholderData);
  // This person's last email drawn from their own template, shown while the template has a mistake.
  const [good, setGood] = useState<{ userId: number; email: EmailPreview } | null>(null);
  if (good && person && good.userId !== person.user_id) setGood(null);
  const drawn = own && !preview.data?.template_problem && !preview.isPlaceholderData;
  if (person && drawn && preview.data && good?.email !== preview.data) {
    setGood({ userId: person.user_id, email: preview.data });
  }
  const email = mistake ? (good && good.userId === person?.user_id ? good.email : undefined) : preview.data;
  return { candidates, person, preview, choose: setChosenId, live, email, mistake, unfilled, checking };
}
