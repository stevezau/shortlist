import { STARTER_ROWS, type StarterId } from "@/lib/rows/starter-rows";

/** One ticked line per starter row. */
export function StarterRowsChoices({
  offered,
  ticked,
  added = [],
  disabled = false,
  onChange,
}: {
  offered: StarterId[];
  ticked: StarterId[];
  /** Rows the server already has: shown ticked, and unticking would not remove them. */
  added?: StarterId[];
  disabled?: boolean;
  onChange: (ticked: StarterId[]) => void;
}) {
  return (
    <ul className="space-y-2">
      {STARTER_ROWS.filter((row) => offered.includes(row.id)).map((row) => {
        const isAdded = added.includes(row.id);
        return (
          <li key={row.id}>
            <label className="flex cursor-pointer items-start gap-3 rounded-lg border bg-card p-3.5">
              <input
                type="checkbox"
                className="mt-0.5 h-4 w-4 shrink-0 accent-foreground"
                checked={isAdded || ticked.includes(row.id)}
                disabled={isAdded || disabled}
                onChange={(event) =>
                  onChange(event.target.checked ? [...ticked, row.id] : ticked.filter((id) => id !== row.id))
                }
              />
              <span className="min-w-0 space-y-1">
                <span className="block text-sm font-medium leading-snug">{row.title}</span>
                <span className="block text-xs text-muted-foreground">{isAdded ? "Already added." : row.hint}</span>
              </span>
            </label>
          </li>
        );
      })}
    </ul>
  );
}
