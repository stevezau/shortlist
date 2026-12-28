import { Link } from "react-router";

import { Switch } from "@/components/ui/switch";
import { useSettings } from "@/lib/queries";
import { CONNECTIONS_SETTINGS } from "@/lib/rows/row-kinds";
import { SOURCES, sourceBlockedReason } from "@/lib/rows/sources";
import type { CollectionInput } from "@/lib/types";

/** What goes in a "Because you just finished" row: fixed, apart from whether AI names similar titles is added. */
export function RowFinishedFields({
  input,
  set,
}: {
  input: CollectionInput;
  set: (patch: Partial<CollectionInput>) => void;
}) {
  const settings = useSettings();
  const source = SOURCES.find((one) => one.id === "ai_similar")!;
  const blocked = settings.data ? sourceBlockedReason(source, settings.data) : null;
  const on = input.candidate_sources.includes(source.id);
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        The rest of the series, then titles in your libraries that share its story, genres and people, then
        what is popular here. It follows the newest film or show each person finished, and leaves out what they
        have watched.
      </p>
      <div data-setting="candidate_sources" className="flex items-start justify-between gap-4 border-t pt-4">
        <div className="min-w-0 space-y-0.5">
          <p className="text-sm font-medium">{source.label}</p>
          <p className="text-sm text-muted-foreground">{source.desc}</p>
          {blocked && (
            <p className="text-xs text-warning">
              {blocked}{" "}
              <Link to={CONNECTIONS_SETTINGS} className="underline underline-offset-2">
                Connections
              </Link>
            </p>
          )}
        </div>
        <Switch
          checked={on}
          aria-label={`Enable ${source.label} for this row`}
          onCheckedChange={(next) =>
            set({ candidate_sources: next ? ["just_finished", source.id] : ["just_finished"] })
          }
        />
      </div>
    </div>
  );
}
