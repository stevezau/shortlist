import { Link } from "react-router";

import { TurnOnAssistants } from "@/components/assistants/address-form";
import { ErrorState } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { useAssistantStatus } from "@/lib/queries";
import { cn } from "@/lib/utils";

/** AI apps that manage Shortlist: whether they can connect, and turning that on. Its page has the connections. */
export function AssistantAccessCard() {
  const status = useAssistantStatus();
  const { data } = status;

  return (
    <section
      id="assistant-access"
      aria-labelledby="assistant-access-heading"
      className="scroll-mt-32 overflow-hidden rounded-lg border bg-card md:scroll-mt-8"
    >
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b px-4 py-3.5 sm:px-5">
        <div className="flex min-w-0 flex-wrap items-baseline gap-x-3">
          <h2 id="assistant-access-heading" className="text-sm font-semibold">
            AI assistants
          </h2>
          {data && (
            <p className={cn("break-all text-sm", data.enabled ? "text-success" : "text-muted-foreground")}>
              {data.enabled ? `On at ${data.address}` : "Off"}
            </p>
          )}
        </div>
        {data?.enabled && (
          <Button asChild variant="outline" size="sm">
            <Link to="/assistant-access">Connect an app</Link>
          </Button>
        )}
      </div>
      <div className="space-y-4 px-4 py-4 sm:px-5">
        <p className="max-w-prose text-sm text-muted-foreground">
          Let an AI app such as Claude Code or Codex add rows, change settings and start runs for you.
        </p>
        {status.isPending && <Skeleton className="h-16" />}
        {status.isError && <ErrorState compact error={status.error} onRetry={() => void status.refetch()} />}
        {data && !data.enabled && <TurnOnAssistants error={data.configuration_error} setByContainer={data.set_by_container} />}
      </div>
    </section>
  );
}
