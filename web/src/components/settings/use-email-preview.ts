import { useState } from "react";

import type { Form } from "@/components/settings/email-form";
import { cannotGet, wantsEmail } from "@/lib/email-audience";
import { useDebouncedValue } from "@/lib/hooks/use-debounced-value";
import { useEmailPreview } from "@/lib/queries";
import type { EmailStatus } from "@/lib/types";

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
  const preview = useEmailPreview(person?.user_id ?? null, {
    count: Number(form.count),
    ready_count: Number(form.readyCount),
    media: form.media,
    one_of_each: form.oneOfEach,
    request_in: form.requestIn,
    subject: useDebouncedValue(form.subject, 400),
    note: useDebouncedValue(form.note, 400),
    standard_words: form.standardWords,
    ready_text: useDebouncedValue(form.readyText, 400),
    intro: useDebouncedValue(form.intro, 400),
    ready_heading: useDebouncedValue(form.readyHeading, 400),
    ready_button: useDebouncedValue(form.readyButton, 400),
    ask_heading: useDebouncedValue(form.askHeading, 400),
    ask_button: useDebouncedValue(form.askButton, 400),
    style: form.style,
    // A colour box reports every shade the pointer passes over.
    button_color: useDebouncedValue(form.buttonColor, 400),
    image_position: form.imagePosition,
    image_url: useDebouncedValue(form.imageUrl.trim(), 400),
    request_button_color: useDebouncedValue(form.requestButtonColor, 400),
    imdb_links: form.imdbLinks,
    kind_labels: form.kindLabels,
    descriptions: form.descriptions,
    reasons: form.reasons,
    genres: form.genres,
    heading: useDebouncedValue(form.heading, 400),
    inbox_line: useDebouncedValue(form.inboxLine, 400),
    closing: useDebouncedValue(form.closing, 400),
    from_name: useDebouncedValue(form.fromName, 400),
    public_url: useDebouncedValue(form.publicUrl.trim(), 400),
  });
  return { candidates, person, preview, choose: setChosenId };
}
