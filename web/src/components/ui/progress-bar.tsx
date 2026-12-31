import { cn } from "@/lib/utils";

interface ProgressBarProps {
  /** Completed steps. Omit (with `total`) for an indeterminate bar. */
  done?: number;
  /** Total steps. When 0 or undefined the bar renders indeterminate. */
  total?: number;
  /** Steps in progress, drawn lighter after the done ones. Determinate bars only. */
  active?: number;
  /** Accessible name, e.g. "Syncing watch history". */
  label: string;
  className?: string;
}

/**
 * A slim determinate/indeterminate progress bar built on theme tokens.
 *
 * Pass `done`/`total` for a determinate fill; omit them (or pass `total=0`) for an indeterminate
 * sweep, used while waiting on an opaque call whose duration we can't measure. The sweep animation
 * is gated behind `motion-safe` so `prefers-reduced-motion` gets a static bar (rules/frontend.md).
 */
export function ProgressBar({
  done,
  total,
  active = 0,
  label,
  className,
}: ProgressBarProps) {
  const determinate = typeof total === "number" && total > 0;
  const pct = determinate
    ? Math.min(100, Math.round(((done ?? 0) / total) * 100))
    : undefined;
  const activePct = determinate && active > 0 ? Math.min(100 - (pct ?? 0), Math.round((active / total) * 100)) : 0;

  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuemin={determinate ? 0 : undefined}
      aria-valuemax={determinate ? 100 : undefined}
      aria-valuenow={pct}
      className={cn(
        "h-2 w-full overflow-hidden rounded-full bg-muted",
        activePct > 0 && "flex",
        className,
      )}
    >
      {determinate ? (
        <>
          <div
            className="h-full rounded-full bg-primary transition-[width] duration-300 ease-out motion-reduce:transition-none"
            style={{ width: `${pct}%` }}
          />
          {activePct > 0 && (
            <div
              className="h-full bg-primary/40 transition-[width] duration-300 ease-out motion-reduce:transition-none"
              style={{ width: `${activePct}%` }}
            />
          )}
        </>
      ) : (
        // Indeterminate: a fixed-width sliver sweeps across. Static (a third-width bar) when the
        // user prefers reduced motion, so the "working" state is still visible without animation.
        <div className="h-full w-1/3 rounded-full bg-primary motion-safe:animate-progress-indeterminate" />
      )}
    </div>
  );
}
