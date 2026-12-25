import type { UseQueryResult } from "@tanstack/react-query";
import { Inbox, type LucideIcon, RefreshCw } from "lucide-react";
import type { ReactNode } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { ApiError } from "@/lib/api";
import { cn } from "@/lib/utils";

export function ErrorState({
  error,
  onRetry,
  message = "Couldn’t load this. Try again, and check the server log if it keeps failing.",
  compact = false,
}: {
  error: unknown;
  onRetry: () => void;
  /** Shown when the failure carries no reason of its own (no server-written message). */
  message?: string;
  /** One line with the button beside it, for a part of a form rather than a whole view. */
  compact?: boolean;
}) {
  return (
    <div
      role="alert"
      className={cn(
        "flex gap-3 border border-destructive/40",
        compact ? "flex-wrap items-center rounded-md p-3" : "flex-col items-start rounded-lg bg-destructive/10 p-4",
      )}
    >
      <p className="text-sm text-foreground">{error instanceof ApiError ? error.message : message}</p>
      <Button variant="outline" size="sm" onClick={onRetry}>
        <RefreshCw aria-hidden="true" />
        Try again
      </Button>
    </div>
  );
}

export function EmptyState({
  icon: Icon = Inbox,
  title,
  hint,
  action,
}: {
  icon?: LucideIcon;
  title: string;
  hint: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center gap-3 rounded-xl border border-dashed px-6 py-12 text-center">
      {/* Bare, never on a tile: the design direction has no icon tiles. */}
      <Icon aria-hidden="true" className="h-6 w-6 text-muted-foreground" />
      <div className="space-y-1">
        <p className="font-medium">{title}</p>
        <p className="mx-auto max-w-sm text-sm text-muted-foreground">{hint}</p>
      </div>
      {action}
    </div>
  );
}

interface QueryBoundaryProps<T> {
  query: UseQueryResult<T>;
  /** Loading state — always a skeleton, never a spinner-only page. */
  skeleton: ReactNode;
  /** When true for the loaded data, render `empty` instead of `children`. */
  isEmpty?: (data: T) => boolean;
  empty?: ReactNode;
  /** What failed to load, for a failure with no reason of its own. */
  errorMessage?: string;
  children: (data: T) => ReactNode;
}

/**
 * Renders the four mandatory data-view states (rules/frontend.md):
 * loading skeleton → error with retry → empty with explanation → success.
 */
export function QueryBoundary<T>({
  query,
  skeleton,
  isEmpty,
  empty,
  errorMessage,
  children,
}: QueryBoundaryProps<T>) {
  if (query.isPending) return <>{skeleton}</>;
  // A failed refetch keeps the data it had. Swapping the content for an error would unmount it, and
  // with it anything half-typed.
  if (query.data === undefined)
    return (
      <ErrorState error={query.error} message={errorMessage} onRetry={() => void query.refetch()} />
    );
  return (
    <>
      {query.isError && (
        <MutationAlert
          error={query.error}
          lead="Couldn’t refresh this, so it may be out of date."
          fallback="Check the server log if it keeps failing."
          onRetry={() => void query.refetch()}
          className="mb-3"
        />
      )}
      {isEmpty?.(query.data) && empty ? empty : children(query.data)}
    </>
  );
}
