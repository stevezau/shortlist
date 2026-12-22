import { Check, Copy, TriangleAlert } from "lucide-react";

import { Button } from "@/components/ui/button";
import { useCopy } from "@/lib/use-copy";

/** A copy-to-clipboard button that flips to a check for a moment, or to an error: a silent clipboard
 *  failure leaves someone pasting whatever they copied last. */
export function CopyButton({
  value,
  label = "Copy",
}: {
  value: string;
  label?: string;
}) {
  const { state, copy } = useCopy();
  return (
    <Button
      type="button"
      variant="outline"
      size="sm"
      onClick={() => copy(value)}
    >
      {state === "copied" ? (
        <Check aria-hidden="true" />
      ) : state === "error" ? (
        <TriangleAlert aria-hidden="true" />
      ) : (
        <Copy aria-hidden="true" />
      )}
      {state === "copied"
        ? "Copied"
        : state === "error"
          ? "Couldn’t copy"
          : label}
    </Button>
  );
}
