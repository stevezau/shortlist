import { useEffect, useId, useRef, useState } from "react";

import { DiscardDialog } from "@/components/discard-dialog";
import { Button } from "@/components/ui/button";
import { exampleLine, type AgentExample } from "@/lib/rows/agent";
import { cn } from "@/lib/utils";

const GROUPS = ["Simple", "Detailed"] as const;

/** Ready requests in two groups. Pressing one asks first when `replaces` says what would be lost. */
export function AgentExamples<Example extends AgentExample>({
  examples,
  limit,
  grid = false,
  replaces,
  onUse,
}: {
  examples: Example[];
  /** How many of each group show before "More examples"; all of them when unset. */
  limit?: number;
  /** Cards side by side where the screen has room; one column otherwise. */
  grid?: boolean;
  /** What using one would replace, or null to use it at once. */
  replaces: (example: Example) => string | null;
  onUse: (example: Example) => void;
}) {
  const id = useId();
  const [more, setMore] = useState(false);
  const [asked, setAsked] = useState<{ example: Example; loses: string } | null>(null);
  const groups = GROUPS.map((group) => ({ group, all: examples.filter((example) => example.group === group) }));
  const hidden = !more && limit !== undefined && groups.some(({ all }) => all.length > limit);

  // "More examples" goes away when pressed, so focus moves to the first one it showed.
  const firstNew =
    limit === undefined ? undefined : groups.flatMap(({ all }) => all.slice(limit))[0]?.prompt;
  const firstNewRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (more) firstNewRef.current?.focus();
  }, [more]);

  return (
    <div className="space-y-3">
      {groups.map(
        ({ group, all }) =>
          all.length > 0 && (
            <div key={group} className="space-y-1.5">
              <h3 id={`${id}-${group}`} className="text-sm font-medium">
                {group}
              </h3>
              <ul aria-labelledby={`${id}-${group}`} className={cn("grid grid-cols-1 gap-1.5", grid && "sm:grid-cols-2 xl:grid-cols-3")}>
                {all.slice(0, more ? undefined : limit).map((example) => (
                  <li key={example.prompt} className="min-w-0">
                    <button
                      ref={example.prompt === firstNew ? firstNewRef : undefined}
                      type="button"
                      onClick={() => {
                        const loses = replaces(example);
                        if (loses === null) onUse(example);
                        else setAsked({ example, loses });
                      }}
                      className="flex h-full w-full flex-col rounded-md border border-border-strong bg-elevated px-3 py-2 text-left hover:bg-raised focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      <span className="block text-sm [overflow-wrap:anywhere]">{example.prompt}</span>
                      <span className="mt-auto block pt-1 text-xs text-muted-foreground">{exampleLine(example)}</span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          ),
      )}
      {hidden && (
        <Button type="button" variant="outline" size="sm" onClick={() => setMore(true)}>
          More examples
        </Button>
      )}
      <DiscardDialog
        open={asked !== null}
        title="Use this example?"
        description={asked?.loses ?? ""}
        confirmLabel="Use this example"
        onKeep={() => setAsked(null)}
        onConfirm={() => {
          if (asked) onUse(asked.example);
          setAsked(null);
        }}
      />
    </div>
  );
}
