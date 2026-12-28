import exampleRow from "@/assets/picked-for-you-row.webp";
import { Button } from "@/components/ui/button";

import type { StepProps } from "./step-props";

/** Step 0: what a row looks like, what it changes and what it needs. Then one button. */
export function StepWelcome({ next }: StepProps) {
  return (
    <div className="space-y-8">
      <img
        src={exampleRow}
        width={1000}
        height={304}
        alt="A Movies Picked for You row on a Plex Home screen"
        // Cut from the right on a phone, so the row's name stays readable.
        className="h-32 w-full rounded-lg border object-cover object-left sm:h-auto"
      />
      <div className="space-y-3 text-sm text-muted-foreground">
        <p>
          Shortlist saves your current sharing settings before it changes them. Uninstall removes only what Shortlist added.
        </p>
        <p>You need a Plex server with Plex Pass, and a free TMDB key. An AI provider is optional.</p>
      </div>

      <Button size="lg" onClick={next}>
        Get started
      </Button>
    </div>
  );
}
