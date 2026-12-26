import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";

import { useEventNames } from "@/components/activity/use-event-names";
import { MutationAlert } from "@/components/mutation-alert";
import { EmptyState, ErrorState } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { describeChange } from "@/lib/describe-change";
import { queryKeys, useClearedErrors, useServiceErrors } from "@/lib/queries";
import { longDateTime } from "@/lib/when";

/**
 * The Activity page's "Errors" tab: the errors recorded outside a run, newest first. It is where the bell's
 * "errors in the last day" alert lands, and the server filters both with one definition.
 */
export function ErrorsList() {
  const queryClient = useQueryClient();
  const [showCleared, setShowCleared] = useState(false);
  const errors = useServiceErrors(showCleared);
  const cleared = useClearedErrors();
  const names = useEventNames();
  const events = errors.data?.pages.flat() ?? [];
  const newest = events[0]?.id;
  const clear = useMutation({
    mutationFn: api.clearErrors,
    onSuccess: () => {
      toast.success("Errors cleared");
      setShowCleared(false);
      return Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.serviceErrors }),
        queryClient.invalidateQueries({ queryKey: queryKeys.notifications }),
      ]);
    },
  });

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="min-w-[16rem] max-w-[90ch] flex-1 text-sm leading-relaxed text-muted-foreground">
          Errors from outside a run, newest first. A run&rsquo;s own errors are on the Runs page, and a job that gave
          up is on Job history.
        </p>
        {/* The newest id on screen, so an error that arrives meanwhile is never cleared unseen. */}
        {newest !== undefined && newest > (cleared.data?.cleared_through_id ?? 0) && (
          <Button variant="outline" size="sm" loading={clear.isPending} onClick={() => clear.mutate(newest)}>
            Clear errors
          </Button>
        )}
      </div>

      {clear.isError && <MutationAlert error={clear.error} fallback="Couldn’t clear the errors. Try again." />}

      {errors.isPending ? (
        <Skeleton className="h-72 w-full" />
      ) : errors.isError && errors.data === undefined ? (
        <ErrorState error={errors.error} onRetry={() => void errors.refetch()} />
      ) : events.length === 0 ? (
        <EmptyState title="No errors" hint="A new error shows up here and in the bell." />
      ) : (
        <ul className="divide-y overflow-hidden rounded-xl border bg-card">
          {events.map((event) => {
            const description = describeChange(event, names);
            return (
              <li key={event.id} className="space-y-1 px-4 py-3">
                <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                  <span className="flex min-w-0 flex-wrap items-baseline gap-x-2 [overflow-wrap:anywhere]">
                    <span className="font-semibold">{description.who}</span>
                    {description.what && <span className="text-muted-foreground">{description.what}</span>}
                  </span>
                  <time dateTime={event.ts} className="text-sm text-muted-foreground tabular-nums">
                    {longDateTime(event.ts)}
                  </time>
                </div>
                <p className="[overflow-wrap:anywhere]">{description.change}</p>
              </li>
            );
          })}
        </ul>
      )}

      {/* A failed refresh or older page keeps what is already on screen, so it is reported beside it. */}
      {errors.isError && errors.data !== undefined && (
        <MutationAlert
          error={errors.error}
          fallback="Couldn’t load the errors. Check the server log if it keeps failing."
          onRetry={() => void (errors.isFetchNextPageError ? errors.fetchNextPage() : errors.refetch())}
        />
      )}

      {errors.hasNextPage && (
        <Button
          variant="outline"
          size="sm"
          loading={errors.isFetchingNextPage}
          onClick={() => void errors.fetchNextPage()}
        >
          Load older errors
        </Button>
      )}

      {(showCleared || cleared.data?.hidden) && (
        <button
          type="button"
          onClick={() => setShowCleared(!showCleared)}
          className="block rounded text-sm text-muted-foreground underline underline-offset-4 hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {showCleared ? "Hide cleared errors" : "Show cleared errors"}
        </button>
      )}
    </div>
  );
}
