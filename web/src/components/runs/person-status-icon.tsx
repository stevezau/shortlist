import { Clock3, Loader2 } from "lucide-react";

import type { PersonPhase } from "@/lib/run-stages";
import { cn } from "@/lib/utils";

/** The mark beside a person's live status: a dot while writing to Plex, a clock while waiting for
 *  it, a spinner for everything else. */
export function PersonStatusIcon({ phase, className }: { phase: PersonPhase; className?: string }) {
  if (phase === "writing")
    return <span aria-hidden="true" className={cn("size-1.5 shrink-0 rounded-full bg-primary", className)} />;
  if (phase === "waiting") return <Clock3 aria-hidden="true" className={cn("size-3.5 shrink-0", className)} />;
  return <Loader2 aria-hidden="true" className={cn("size-3.5 shrink-0 animate-spin motion-reduce:animate-none", className)} />;
}
