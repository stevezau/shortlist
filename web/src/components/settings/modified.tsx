import type { Modified } from "@/components/settings/modified-marks";

/** The one mark on a changed setting: the way back, naming the value it goes back to. */
export function ModifiedDefault({ modified, name }: { modified?: Modified; name: string }) {
  if (!modified) return null;
  return (
    <p className="text-xs text-muted-foreground">
      <button
        type="button"
        onClick={modified.reset}
        aria-label={`Use default (${modified.defaultLabel}) for ${name}`}
        className="rounded-sm text-left underline underline-offset-2 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        Use default ({modified.defaultLabel})
      </button>
    </p>
  );
}
