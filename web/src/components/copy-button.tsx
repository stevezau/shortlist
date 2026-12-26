import { Check, Copy, TriangleAlert } from "lucide-react";

import { Button } from "@/components/ui/button";
import { useCopy } from "@/lib/hooks/use-copy";

/** Every copy-to-clipboard button: it flips to a check for a moment, or to an error, because a silent
 *  clipboard failure leaves someone pasting whatever they copied last. A function for `text` is only
 *  called on click, for text that has to be fetched first. */
export function CopyButton({
  text,
  label = "Copy",
  copiedLabel = "Copied",
  failedLabel = "Couldn’t copy",
  pendingLabel,
  size = "sm",
  disabled,
}: {
  text: string | (() => string | Promise<string>);
  label?: string;
  copiedLabel?: string;
  failedLabel?: string;
  /** For text that takes a while to fetch: shown, with the button held, until it has been copied. */
  pendingLabel?: string;
  size?: "sm" | "default";
  disabled?: boolean;
}) {
  const { state, copy } = useCopy();
  const pending = state === "copying" && pendingLabel !== undefined;
  const Icon = state === "copied" ? Check : state === "error" ? TriangleAlert : Copy;
  return (
    <Button
      type="button"
      variant="outline"
      size={size}
      disabled={disabled || pending}
      onClick={() => copy(typeof text === "function" ? text() : text)}
    >
      <Icon aria-hidden="true" />
      <span aria-live="polite">{pending ? pendingLabel : state === "copied" ? copiedLabel : state === "error" ? failedLabel : label}</span>
    </Button>
  );
}
