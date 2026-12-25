import type { MouseEvent } from "react";

/**
 * Whether a click landed on a control inside a clickable row or card, which then has to leave it
 * alone. Checked on the target, so a link or button added later needs no `stopPropagation` of its own.
 */
export function clickedControl(event: MouseEvent): boolean {
  return (event.target as Element).closest("a,button,input,select,textarea,summary,details") !== null;
}
