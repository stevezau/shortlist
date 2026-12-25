import { Button } from "@/components/ui/button";

import type { StepProps } from "./step-props";

/** Step 0: what this does, in two sentences. Then one button. */
export function StepWelcome({ next }: StepProps) {
  return (
    <div className="space-y-8">
      <div className="space-y-3 text-sm text-muted-foreground">
        <p>
          Each person gets a Picked for You row on their Home screen, built from their watch history.
        </p>
        <p>
          Shortlist saves your current sharing settings before it changes them. Uninstall removes only what Shortlist added.
        </p>
        <p>You need a Plex server and a free TMDB key. An AI provider is optional.</p>
      </div>

      <Button size="lg" onClick={next}>
        Get started
      </Button>
    </div>
  );
}
