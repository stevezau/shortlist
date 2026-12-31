import { useEffect, useRef, useState } from "react";

import type { Form, SetField } from "@/components/settings/email-form";
import { useAskEmailTemplate, useEmailTemplateInfo } from "@/lib/queries";

/** A template as it was, kept for this visit only. */
export interface Snapshot {
  id: number;
  label: string;
  template: string;
}

const MOST_SNAPSHOTS = 10;
const LABEL_CHARS = 60;

const short = (words: string) => (words.length > LABEL_CHARS ? `${words.slice(0, LABEL_CHARS).trimEnd()}…` : words);

/**
 * The state behind the owner's own template: the starter and saved versions, this visit's snapshots, and the AI's
 * change with its undo. Kept by the section, so it lasts while the owner moves between tabs and designs.
 */
export function useEmailTemplate(form: Form, set: SetField, showing: boolean) {
  // What is on the page, saved or not, so switching from Standard keeps the look on screen.
  const look = {
    style: form.style,
    button_color: form.buttonColor,
    request_button_color: form.requestButtonColor,
    image_position: form.imagePosition,
    descriptions: form.descriptions,
  };
  const info = useEmailTemplateInfo(look, showing && form.templateMode === "own");
  const ask = useAskEmailTemplate();
  const [change, setChange] = useState("");
  const [answer, setAnswer] = useState<{ said: string; before: string; snapshot: number | null } | null>(null);
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const nextId = useRef(0);
  const typed = useRef(false);
  const wantsStarter = useRef(false);

  // While another look loads, the last answer is still shown, and its starter is for the look before.
  const starter = info.isPlaceholderData ? undefined : info.data?.starter;
  // The last starter the box has held. The server's own moves with the look.
  const [filled, setFilled] = useState<string | null>(null);
  if (starter !== undefined && form.template === starter && filled !== starter) setFilled(starter);
  useEffect(() => {
    if (form.templateMode !== "own" || starter === undefined || ask.isPending) return;
    // A box nobody has typed in follows the look. One the owner emptied stays empty.
    const unedited = wantsStarter.current ? !form.template : form.template === filled;
    wantsStarter.current = false;
    if (unedited && form.template !== starter) set("template", starter);
  });

  /** Keeps `template` to go back to, and says which entry holds it. */
  const keep = (label: string, template: string): number | null => {
    typed.current = false;
    if (!template) return null;
    if (snapshots[0]?.template === template) return snapshots[0].id;
    const id = ++nextId.current;
    setSnapshots((current) => [{ id, label, template }, ...current].slice(0, MOST_SNAPSHOTS));
    return id;
  };

  const replace = (template: string) => {
    setAnswer(null);
    set("template", template);
  };

  return {
    info,
    ask,
    change,
    setChange,
    answer,
    snapshots,
    filled,
    choose: (mode: Form["templateMode"]) => {
      wantsStarter.current = mode === "own" && !form.template;
      set("templateMode", mode);
    },
    /** A change the owner makes by hand. */
    edit: (template: string) => {
      if (!typed.current) {
        keep("Before your edits", form.template);
        typed.current = true;
      }
      replace(template);
    },
    startAgain: () => {
      if (starter === undefined) return;
      keep("Before starting again", form.template);
      replace(starter);
    },
    goBack: (template: string) => {
      keep("Before going back", form.template);
      replace(template);
    },
    askAI: () => {
      setAnswer(null);
      // Callbacks given to `mutate` are dropped if the page has gone or the changes were discarded.
      ask.mutate(
        { template: form.template, change: change.trim() },
        {
          onSuccess: (result, sent) => {
            const snapshot = keep(`Before “${short(sent.change)}”`, sent.template);
            set("template", result.template);
            setAnswer({ said: result.said, before: sent.template, snapshot });
            setChange("");
          },
        },
      );
    },
    undo: () => {
      if (!answer) return;
      typed.current = false;
      setSnapshots((current) => current.filter((entry) => entry.id !== answer.snapshot));
      replace(answer.before);
    },
    reset: () => {
      typed.current = false;
      wantsStarter.current = false;
      setAnswer(null);
      ask.reset();
    },
  };
}

export type EmailTemplateState = ReturnType<typeof useEmailTemplate>;
