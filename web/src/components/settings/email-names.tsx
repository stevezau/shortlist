import { Link } from "react-router";

import { Button } from "@/components/ui/button";

export function NameButtons({
  names,
  hintId,
  hint,
  onInsert,
}: {
  /** Each name and what it becomes. */
  names: readonly (readonly [string, string])[];
  hintId: string;
  hint: string;
  onInsert: (name: string) => void;
}) {
  return (
    <div className="space-y-2 p-4 sm:px-5">
      <p id={hintId} className="text-sm text-muted-foreground">
        {hint}
      </p>
      <div role="group" aria-label="Names to insert" className="flex flex-wrap gap-2">
        {names.map(([name, means]) => (
          <Button key={name} type="button" variant="outline" size="sm" onClick={() => onInsert(name)}>
            <span className="font-mono text-xs text-chart">{name}</span> {means}
          </Button>
        ))}
      </div>
    </div>
  );
}

/** Where `{user}` is chosen for every email. */
export function EmailNamesLink() {
  return (
    <p className="p-4 text-sm text-muted-foreground sm:px-5">
      Choose what emails call people under{" "}
      <Link to="/settings/defaults#names" className="underline underline-offset-4">
        Defaults
      </Link>
      .
    </p>
  );
}
