import { Clock3, Loader2 } from "lucide-react";

import { Badge } from "@/components/ui/badge";
import type { PersonPhase } from "@/lib/runs/run-stages";
import { cn } from "@/lib/utils";

/** The mark beside a person's live status: a dot while writing to Plex, a clock while waiting for
 *  it, a spinner for everything else. */
export function PersonStatusIcon({ phase, className }: { phase: PersonPhase; className?: string }) {
  if (phase === "writing")
    return <span aria-hidden="true" className={cn("size-1.5 shrink-0 rounded-full bg-primary", className)} />;
  if (phase === "waiting") return <Clock3 aria-hidden="true" className={cn("size-3.5 shrink-0", className)} />;
  return <Loader2 aria-hidden="true" className={cn("size-3.5 shrink-0 animate-spin motion-reduce:animate-none", className)} />;
}

/** The badge on a row or a person the run has not finished: Building once it has started on them,
 *  Waiting before. */
export function LiveStateBadge({ building, className }: { building: boolean; className?: string }) {
  return building ? (
    <Badge variant="accent" className={className}>
      <PersonStatusIcon phase="working" className="size-3" />
      Building
    </Badge>
  ) : (
    <Badge variant="outline" className={cn("font-medium text-muted-foreground", className)}>
      <Clock3 aria-hidden="true" className="size-3" />
      Waiting
    </Badge>
  );
}
