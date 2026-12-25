import { type ChangeEvent, type KeyboardEvent, useState } from "react";

import { changedWithoutFocus } from "@/lib/unfocused-change";

/**
 * The text of a number box, held while someone types so that a half-typed number is never saved.
 *
 * What was typed is committed on blur or Enter, or at once for a change made without focus
 * (`changedWithoutFocus`). With nothing typed the box shows `value`, so it follows a change made
 * elsewhere.
 *
 * @param value - What the box shows while nothing is being typed; null shows an empty box.
 * @param onCommit - Gets the typed text, and only when something was typed. Parsing is the caller's:
 *   a blank box means "keep the value" in most fields and "no limit" in others.
 * @returns The props to spread onto the input.
 */
export function useNumberBuffer(value: number | null, onCommit: (typed: string) => void) {
  const [draft, setDraft] = useState<string | null>(null);
  const commit = (typed: string | null) => {
    if (typed === null) return;
    setDraft(null);
    onCommit(typed);
  };
  return {
    value: draft ?? value ?? "",
    onChange: (event: ChangeEvent<HTMLInputElement>) => {
      if (changedWithoutFocus(event.currentTarget)) commit(event.target.value);
      else setDraft(event.target.value);
    },
    onBlur: () => commit(draft),
    onKeyDown: (event: KeyboardEvent<HTMLInputElement>) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      commit(draft);
    },
  };
}
