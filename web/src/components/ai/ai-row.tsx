import type { ReactNode } from "react";

import { cn } from "@/lib/utils";

/** One AI connection that is made by signing in, in the group of connection cards in Settings. */
export function AiRow({
  id,
  title,
  connected = false,
  glyph,
  purpose,
  children,
}: {
  id: string;
  title: string;
  connected?: boolean;
  glyph: ReactNode;
  purpose: string;
  children: ReactNode;
}) {
  return (
    <section
      id={id}
      data-testid={id}
      aria-labelledby={`${id}-title`}
      className="scroll-mt-32 space-y-2 px-4 py-4 sm:px-5 md:scroll-mt-8"
    >
      <div className="flex items-center gap-3">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border bg-elevated [&>svg]:h-4 [&>svg]:w-4 [&>svg]:text-primary">
          {glyph}
        </span>
        <h3 id={`${id}-title`} className="flex flex-wrap gap-x-2 text-sm font-semibold leading-6">
          {title}
          <span className={cn("font-normal", connected ? "text-success" : "text-muted-foreground")}>
            {connected ? "Connected" : "Not connected"}
          </span>
        </h3>
      </div>
      <div className="space-y-3 sm:pl-11">
        <p className="max-w-prose text-sm text-muted-foreground">{purpose}</p>
        {children}
      </div>
    </section>
  );
}
