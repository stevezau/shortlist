import type { ComponentProps } from "react";
import { Link, useLocation } from "react-router";

import type { RequestsFormState } from "@/components/settings/requests/use-requests-form";
import { Button } from "@/components/ui/button";

/** Keeps a linked field clear of the sticky bars above it. */
export const ANCHOR = "scroll-mt-32 md:scroll-mt-8";

// The server's bounds (`settings/validation.py`). One value out of range refuses the whole save, so no
// box hands the form one.
export const MAX_PER_RUN_LIMIT = 100;
export const MAX_RATING = 10;
export const MAX_DEMAND = 1000;
export const MAX_VOTES = 1_000_000;
export const MAX_YEAR = 2999;

/** An in-tab link to another Requests page, or to a field on one. */
export function PageLink({ to, ...props }: { to: string } & Omit<ComponentProps<typeof Link>, "to">) {
  const { search } = useLocation();
  return <Link className="text-foreground underline underline-offset-4" {...props} to={{ search, hash: `#${to}` }} />;
}

/** The way to connect the chosen route, or nothing once it is connected. */
export function ConnectBox({ requests }: { requests: RequestsFormState }) {
  const { viaSeerr, overseerrConnected, radarrConnected, sonarrConnected, goToConnections } = requests;
  if (viaSeerr ? overseerrConnected : radarrConnected || sonarrConnected) return null;
  return (
    <div className="space-y-2 rounded-lg border border-primary/40 bg-primary/5 p-4">
      <p className="text-sm font-medium">
        {viaSeerr ? "Connect Overseerr to start requesting" : "Connect Radarr or Sonarr to start requesting"}
      </p>
      <p className="text-sm text-muted-foreground">
        {viaSeerr
          ? "Add its address and API key in Connections, then come back. Jellyseerr works the same way."
          : "Add the address and API key of at least one in Connections, then come back."}
      </p>
      <Button variant="outline" size="sm" onClick={goToConnections}>
        Go to Connections
      </Button>
    </div>
  );
}

/** A page that has nothing to set while Find missing titles is off. */
export function TurnOnFirst() {
  return (
    <div className="space-y-2 rounded-lg border border-primary/40 bg-primary/5 p-4">
      <p className="text-sm font-medium">Turn on Find missing titles first</p>
      <Button asChild variant="outline" size="sm">
        <PageLink to="requests">Go to Basics</PageLink>
      </Button>
    </div>
  );
}
