import type { ReactNode } from "react";

/**
 * Says why a control is disabled. A disabled button takes no pointer events, so a `title` on it is
 * never shown: the reason goes on a wrapper that does. It is the `aria-label` too, for assistive tech.
 *
 * A disabled button takes no focus either, so a reason keyboard users need must also be visible text.
 * Without a `reason` the control is rendered as it is.
 */
export function DisabledReason({ reason, children }: { reason: string | undefined; children: ReactNode }) {
  if (!reason) return children;
  return (
    <span title={reason} aria-label={reason} className="inline-flex max-w-full cursor-not-allowed">
      {children}
    </span>
  );
}
