import { useEventNames } from "@/components/activity/use-event-names";
import { MutationAlert } from "@/components/mutation-alert";
import { EmptyState, ErrorState } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { describeChange } from "@/lib/describe-change";
import { useServiceErrors } from "@/lib/queries";
import { longDateTime } from "@/lib/when";

/**
 * The Activity page's "Errors" tab: the errors recorded outside a run, newest first. It is where the bell's
 * "errors in the last day" alert lands, and the server filters both with one definition.
 */
export function ErrorsList() {
  const errors = useServiceErrors();
  const names = useEventNames();
  const events = errors.data?.pages.flat() ?? [];

  return (
    <div className="space-y-4">
      <p className="max-w-[90ch] text-sm leading-relaxed text-muted-foreground">
        Errors from outside a run, newest first. A run&rsquo;s own errors are on the Runs page, and a job that gave up
        is on Job history.
      </p>

      {errors.isPending ? (
        <Skeleton className="h-72 w-full" />
      ) : errors.isError && errors.data === undefined ? (
        <ErrorState error={errors.error} onRetry={() => void errors.refetch()} />
      ) : events.length === 0 ? (
        <EmptyState title="No errors recorded" hint="An error from outside a run appears here." />
      ) : (
        <ul className="divide-y overflow-hidden rounded-xl border bg-card">
          {events.map((event) => {
            const description = describeChange(event, names);
            return (
              <li key={event.id} className="space-y-1 px-4 py-3">
                <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                  <span className="min-w-0 font-semibold [overflow-wrap:anywhere]">
                    {description.who}
                    {description.what && (
                      <span className="font-normal text-muted-foreground"> · {description.what}</span>
                    )}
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
    </div>
  );
}
