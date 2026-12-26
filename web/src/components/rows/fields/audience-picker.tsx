import { ChevronDown } from "lucide-react";
import { useState, type ReactNode } from "react";

import { Segmented } from "@/components/fields/segmented";
import { people } from "@/lib/format";
import type { CollectionInput, User } from "@/lib/types";
import { cn } from "@/lib/utils";

type AudiencePatch = Pick<CollectionInput, "audience" | "audience_user_ids">;

/**
 * "Who gets this row?" — Everyone vs a hand-picked subset, above the people list. The list can be a long
 * scroll on a big server, so for a subset it's tucked behind a disclosure: expanded when you first choose
 * "Choose people", collapsed to a one-line summary when you reopen the editor.
 * Emits a patch the caller merges into its draft.
 */
export function AudiencePicker({
  audience,
  audienceUserIds,
  users,
  onChange,
  hiddenLabel,
  quietCount = false,
  children,
}: {
  audience: CollectionInput["audience"];
  audienceUserIds: number[];
  users: User[];
  onChange: (patch: AudiencePatch) => void;
  /** Names the group for screen readers where a heading above already asks the question. */
  hiddenLabel?: string;
  /** The caller says who Everyone reaches, so only the nobody-enabled warning shows here. */
  quietCount?: boolean;
  /** Under the choice: the people list, or who "Everyone" reaches. */
  children: ReactNode;
}) {
  const [expanded, setExpanded] = useState(false);
  const chosen = audienceUserIds.length;
  const enabledCount = users.filter((user) => user.enabled).length;
  return (
    <div className="space-y-2">
      <Segmented
        {...(hiddenLabel ? { ariaLabel: hiddenLabel } : { legend: "Audience" })}
        value={audience}
        onChange={(next) => {
          if (next === "subset") setExpanded(true); // choosing people opens the list to pick them
          onChange({ audience: next, audience_user_ids: audienceUserIds });
        }}
        options={[
          { value: "everyone", label: "Everyone" },
          { value: "subset", label: "Choose people" },
        ]}
      />
      {/* "Everyone" means every ENABLED user, not every Plex account — spell out the real reach so a
          mostly-disabled roster doesn't look like the row is broken. */}
      {audience === "everyone" && users.length > 0 && !(quietCount && enabledCount > 0) && (
        <p
          className={cn(
            "text-xs",
            enabledCount === 0 ? "text-warning" : "text-muted-foreground",
          )}
        >
          {enabledCount === 0
            ? "Nobody is enabled. Enable people on the Users page."
            : `Everyone enabled (${enabledCount} of ${users.length}).`}
          {enabledCount > 0 &&
            enabledCount < users.length &&
            " Enable more on the Users page."}
        </p>
      )}
      <div className="mt-2 border-t">
          {audience === "subset" && <button
            type="button"
            onClick={() => setExpanded((open) => !open)}
            aria-expanded={expanded}
            className="flex w-full items-center justify-between gap-2 rounded-md py-2 text-left text-sm hover:bg-elevated focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <span className={cn(chosen === 0 && "text-warning")}>
              {users.length === 0
                ? "No users yet"
                : chosen === 0
                  ? "Pick at least one person"
                  : `${chosen} of ${people(users.length)} chosen`}
            </span>
            <ChevronDown
              aria-hidden="true"
              className={cn(
                "h-4 w-4 shrink-0 text-muted-foreground transition-transform",
                expanded && "rotate-180",
              )}
            />
          </button>}
          {(audience === "everyone" || expanded) && (
            <div className="space-y-3 pt-2">
              {audience === "subset" && <p className="text-xs text-muted-foreground">Disabled or paused people get no row until they are enabled and unpaused.</p>}
              {children}
            </div>
          )}
      </div>
    </div>
  );
}
