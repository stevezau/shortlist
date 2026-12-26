import { ArrowRight, Bot, TriangleAlert } from "lucide-react";
import { Link } from "react-router";
import { useQuery } from "@tanstack/react-query";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { SettingsPanel } from "@/components/settings/section-layout";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { queryKeys } from "@/lib/queries";

/** Status and entry point only; detailed grant management has its own full-width screen. */
export function AssistantAccessCard() {
  const status = useQuery({ queryKey: queryKeys.assistantStatus, queryFn: api.getAssistantStatus });

  return (
    <section id="assistant-access" aria-labelledby="assistant-access-heading" className="scroll-mt-32 space-y-3 md:scroll-mt-8">
      <h2 id="assistant-access-heading" className="text-lg font-semibold tracking-tight">AI assistants</h2>
      <SettingsPanel>
        <div className="px-4 py-4 sm:px-5">
          {status.isPending ? <Skeleton className="h-24" /> : status.isError ? (
            <div className="flex items-start gap-3" role="alert"><TriangleAlert aria-hidden="true" className="mt-0.5 h-5 w-5 text-destructive-text" /><div><p className="text-sm font-medium">Couldn’t check assistant access</p><Button variant="outline" size="sm" className="mt-3" onClick={() => void status.refetch()}>Try again</Button></div></div>
          ) : (
            <div className="flex flex-wrap items-start justify-between gap-4">
              <div className="flex min-w-0 flex-1 basis-72 items-start gap-3">
                <Bot aria-hidden="true" className="mt-0.5 h-5 w-5 shrink-0 text-muted-foreground" />
                <div className="min-w-0 space-y-2">
                  <Badge variant={status.data.enabled ? "success" : "secondary"}>{status.data.enabled ? "Enabled" : "Off"}</Badge>
                  <p className="max-w-prose text-sm font-medium">Connect ChatGPT, Claude or Codex to view or manage Shortlist.</p>
                  <p className="max-w-prose text-sm text-muted-foreground">Choose View only or Manage Shortlist for each connection. Runs use your saved settings and may incur provider charges. Disconnecting an assistant ends its access. Assistants do not use your owner API token.</p>
                  {!status.data.enabled && <p className="text-xs text-muted-foreground">{status.data.configuration_error ?? status.data.configuration_hint}</p>}
                </div>
              </div>
              <Button asChild variant="outline"><Link to="/assistant-access">{status.data.enabled ? "Manage connections" : "Connect an assistant"} <ArrowRight aria-hidden="true" /></Link></Button>
            </div>
          )}
        </div>
      </SettingsPanel>
    </section>
  );
}
