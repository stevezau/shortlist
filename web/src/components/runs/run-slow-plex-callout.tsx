import { Turtle } from "lucide-react";

import { DOCS_SLOW_RUNS_URL } from "@/lib/support";
import type { RunStats } from "@/lib/types";

/**
 * Names the smart collections in Plex that make every row change slow, and the rule change that fixes them.
 *
 * Reporting only: Shortlist never edits a collection it did not create. Absent or empty means this run
 * found nothing (or did not look), so nothing is drawn.
 */
export function RunSlowPlexCallout({
  found,
}: {
  found: RunStats["slow_smart_collections"];
}) {
  if (!found || found.length === 0) return null;
  const several = found.length > 1;

  return (
    <div
      role="status"
      data-testid="run-slow-plex-callout"
      className="grid grid-cols-[auto_minmax(0,1fr)] gap-2.5 rounded-lg border border-warning/40 bg-warning/10 px-3.5 py-3 text-sm"
    >
      <Turtle className="mt-0.5 h-4 w-4 text-warning" aria-hidden="true" />
      <div className="space-y-1.5 [overflow-wrap:anywhere]">
        <p className="font-semibold">
          {several ? "Smart collections slowing this run" : "A smart collection is slowing this run"}
        </p>
        <ul className="space-y-0.5">
          {found.map((entry) => (
            <li key={entry.rating_key}>
              “{entry.title}” in {entry.section_title}
            </li>
          ))}
        </ul>
        <p>
          Change {several ? "each one’s" : "its"} rule “Episode Unwatched” to “Unwatched Episodes” in Plex (or
          “episode_unplayed” to “unplayed_episodes” in Kometa).{" "}
          <a
            href={DOCS_SLOW_RUNS_URL}
            target="_blank"
            rel="noreferrer"
            className="font-medium underline underline-offset-2 hover:text-foreground"
          >
            Why this slows runs
          </a>
        </p>
      </div>
    </div>
  );
}
