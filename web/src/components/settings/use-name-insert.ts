import { type FocusEvent, useLayoutEffect, useRef } from "react";

type Box = HTMLInputElement | HTMLTextAreaElement;

/**
 * Puts a name in braces into the box last typed in, or the `first` one until one has been. `boxes` are the boxes the
 * names work in, by id, with the form key and the most each takes.
 */
export function useNameInsert<K extends string>(
  boxes: Readonly<Record<string, readonly [K, number]>>,
  first: string,
  set: (key: K, value: string) => void,
) {
  const last = useRef(first);
  const cursor = useRef<{ id: string; at: number } | null>(null);
  useLayoutEffect(() => {
    if (!cursor.current) return;
    const box = document.getElementById(cursor.current.id) as Box | null;
    box?.focus();
    box?.setSelectionRange(cursor.current.at, cursor.current.at);
    cursor.current = null;
  });

  const insert = (name: string) => {
    // A box can go, with the titles it speaks of.
    const id = document.getElementById(last.current) ? last.current : first;
    const box = document.getElementById(id) as Box;
    const [key, most] = boxes[id]!;
    const start = box.selectionStart ?? box.value.length;
    const end = box.selectionEnd ?? start;
    const value = box.value.slice(0, start) + name + box.value.slice(end);
    if (value.length > most) return;
    cursor.current = { id, at: start + name.length };
    set(key, value);
  };

  /** Goes on the element around the boxes. */
  const onFocus = (event: FocusEvent) => {
    if (event.target.id in boxes) last.current = event.target.id;
  };

  /** Puts the keyboard at `at` in the box `id`, once the new words are in it. */
  const moveTo = (id: string, at: number) => {
    cursor.current = { id, at };
  };

  return { insert, onFocus, moveTo };
}
