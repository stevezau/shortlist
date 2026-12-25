import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Loader2, X } from "lucide-react";
import { useCallback, useEffect, useId, useRef, useState } from "react";

import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api, ApiError, apiErrorMessage } from "@/lib/api";
import { PlexPinButton } from "@/components/plex-pin-button";
import { queryKeys, useSession } from "@/lib/queries";
import { cn } from "@/lib/utils";
import type { PlexServer, ProbeCheck, ProbeResult } from "@/lib/types";

import type { StepProps } from "./step-props";

function CheckLine({ label, check }: { label: string; check: ProbeCheck }) {
  return (
    <li className="flex items-start gap-2 text-sm">
      {check.ok ? (
        <Check
          className="mt-0.5 h-4 w-4 shrink-0 text-success"
          aria-hidden="true"
        />
      ) : (
        <X
          className="mt-0.5 h-4 w-4 shrink-0 text-destructive-text"
          aria-hidden="true"
        />
      )}
      <span>
        <span className="font-medium">{label}:</span>{" "}
        <span className="text-muted-foreground">{check.message}</span>
      </span>
    </li>
  );
}

function connectionLabel(connection: PlexServer["connections"][number]) {
  if (connection.relay) return "via Plex relay";
  return connection.local ? "on your network" : "over the internet";
}

/**
 * Step 1 — connect your Plex account, pick the server, check it, link it.
 *
 * Signing in with Plex is not a gate in front of the wizard; it IS this step. There is nothing to
 * sign in TO until a server is linked, so a fresh install starts here and this is where you
 * connect the account. Your token never reaches the browser — the backend holds it — and once
 * you're connected this opens straight onto the servers your account can see, with every address
 * Plex advertises for them already tried. Only your network knows which one works from where
 * Shortlist runs, so we test rather than guess. The URL stays editable regardless.
 */
export function StepConnect({ data, update }: StepProps) {
  const [plexUrl, setPlexUrl] = useState(data.plex_url ?? "");
  const urlId = useId();
  const session = useSession();
  const queryClient = useQueryClient();
  const connected = session.data?.authenticated ?? false;

  const servers = useQuery({
    queryKey: ["setup", "servers"],
    queryFn: api.getServers,
    enabled: connected && !data.linked,
    staleTime: 30_000,
  });

  // Only these can be linked, so only these are preselected, checked unasked or counted as answering.
  // A check sends the owner's plex.tv token to the address, which must not reach a shared server
  // without a click.
  const owned = servers.data?.filter((server) => server.owned);

  // Preselect the first address that actually answered — the common case is one click.
  const firstWorking = owned
    ?.flatMap((server) => server.connections)
    .find((connection) => connection.ok)?.uri;
  // Suppressed deliberately: this seeds a user-editable field once from data that arrives async,
  // and then must stop, or a field the owner has just emptied fills itself again. Deriving it would
  // fight the user's own choice on every refetch.
  const seeded = useRef(plexUrl !== "");
  /* eslint-disable react-hooks/set-state-in-effect */
  useEffect(() => {
    if (seeded.current || !firstWorking) return;
    seeded.current = true;
    setPlexUrl((typed) => typed || firstWorking);
  }, [firstWorking]);
  /* eslint-enable react-hooks/set-state-in-effect */

  // The address is the variable, so a result is only ever shown and linked for the address it checked.
  const probe = useMutation({
    mutationFn: (url: string) => api.setupProbe({ plex_url: url }),
  });
  const { mutate: runProbe } = probe;
  const autoChecked = useRef<string | null>(null);
  const runCheck = useCallback(
    (url: string) => {
      autoChecked.current = url;
      runProbe(url);
    },
    [runProbe],
  );
  const isCurrent = probe.variables === plexUrl;
  const result = isCurrent ? probe.data : undefined;
  const checkError = isCurrent ? probe.error : null;
  const checking = isCurrent && probe.isPending;

  // Auto-run the deep checks the moment a discovered address is chosen — whether or not discovery
  // could reach it. Discovery probes plex.direct hostnames, which often fail from where Shortlist
  // runs even when the server's plain LAN address works, so "unreachable" is a hint, not a verdict:
  // clicking one runs the real check so the owner sees for themselves. A manually typed address
  // (not in the discovered list) still uses the Run checks button.
  const discovered = owned?.some((server) =>
    server.connections.some((c) => c.uri === plexUrl),
  );
  useEffect(() => {
    if (discovered && autoChecked.current !== plexUrl) runCheck(plexUrl);
  }, [discovered, plexUrl, runCheck]);

  const link = useMutation({
    mutationFn: ({ url, checked }: { url: string; checked: ProbeResult }) =>
      api.setupLink({
        plex_url: url,
        machine_id: checked.machine_id,
        server_name: checked.server_name,
        version: checked.checks.pms_version.value ?? "",
        owner_account_id: checked.owner_account_id,
        plex_pass: checked.checks.plex_pass.ok,
      }),
    onSuccess: (_ignored, { url, checked }) => {
      update({
        linked: true,
        plex_url: url,
        server_name: checked.server_name,
      });
    },
  });

  if (data.linked) {
    return (
      <div className="space-y-3">
        <p className="inline-flex items-center gap-2 text-success">
          <Check className="h-5 w-5" aria-hidden="true" />
          Linked to {data.server_name ?? "your Plex server"}
        </p>
      </div>
    );
  }

  const needsManualAddress =
    servers.isError || (owned !== undefined && firstWorking === undefined);

  const requiredChecksPass =
    result !== undefined &&
    result.checks.pms_version.ok &&
    result.checks.plex_pass.ok &&
    result.checks.libraries.ok;
  // A 409 means the setup session lapsed; anything else is fixed at the server or in the address.
  const sessionLapsed =
    checkError instanceof ApiError && checkError.status === 409;
  const rerunButton = (
    <Button variant="outline" onClick={() => runCheck(plexUrl)}>
      Re-run checks
    </Button>
  );

  // Nothing here is possible until Shortlist can ask Plex what servers you have — so connecting the
  // account IS the first thing this step does. No password ever reaches Shortlist, and the token it
  // gets back stays on the server.
  if (!connected) {
    return (
      <div className="space-y-4">
        <p className="text-sm text-muted-foreground">
          Shortlist never sees your Plex password.
        </p>
        <PlexPinButton
          onLinked={() => {
            void queryClient.invalidateQueries({ queryKey: queryKeys.session });
          }}
        />
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <section className="space-y-3">
        <h2 className="text-sm font-medium">Your servers</h2>

        {servers.isPending ? (
          <p className="flex items-center gap-2 text-sm text-muted-foreground">
            <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
            Finding your servers…
          </p>
        ) : null}

        {servers.isError ? (
          <div className="space-y-3">
            <p className="text-sm text-destructive-text" role="alert">
              {apiErrorMessage(servers.error, "Couldn’t reach plex.tv.")} Sign
              in with Plex again, or type the server address below.
            </p>
            {/* A setup session can expire (or never existed for a stale login cookie); re-signing
                in re-establishes the Plex token so the server list can load. */}
            <PlexPinButton
              onLinked={() => {
                void queryClient.invalidateQueries({
                  queryKey: queryKeys.session,
                });
                void queryClient.invalidateQueries({
                  queryKey: ["setup", "servers"],
                });
              }}
            />
          </div>
        ) : null}

        {servers.data?.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            Plex says this account owns no servers. If that&rsquo;s wrong, type
            the address below.
          </p>
        ) : null}

        <div className="space-y-3">
          {servers.data?.map((server) => (
            <Card
              key={server.machine_id}
              data-testid={`server-${server.machine_id}`}
            >
              <CardContent className="space-y-2 pt-6">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-medium">{server.name}</span>
                  {server.owned ? (
                    <Badge>owned</Badge>
                  ) : (
                    <Badge variant="secondary">shared with you</Badge>
                  )}
                  {server.version ? (
                    <span className="text-xs text-muted-foreground">
                      {server.version}
                    </span>
                  ) : null}
                </div>
                {/* Shown but not selectable. Shortlist creates collections and rewrites share
                    filters, which only the server's owner may do — and the backend rejects a link
                    to someone else's server, so offering it here would only lead to a dead end. */}
                {!server.owned ? (
                  <p className="text-sm text-muted-foreground">
                    Only the server owner can set up Shortlist. Ask the owner to run their own.
                  </p>
                ) : null}
                <fieldset className="space-y-1.5" disabled={!server.owned}>
                  <legend className="sr-only">
                    Addresses for {server.name}
                  </legend>
                  {server.connections.map((connection) => (
                    <Button
                      key={connection.uri}
                      type="button"
                      variant="outline"
                      size="sm"
                      aria-pressed={plexUrl === connection.uri}
                      // Unreachable addresses stay clickable: discovery only probed the plex.direct
                      // hostname, so selecting one fills the URL and re-runs the real check — and the
                      // owner can then edit it to their LAN address if that hostname won't route.
                      onClick={() => setPlexUrl(connection.uri)}
                      className={cn(
                        "h-auto w-full items-start justify-start gap-2 whitespace-normal break-all py-1.5 text-left font-mono text-xs disabled:opacity-50",
                        // Selected is the raised recipe, never a filled amber bar: amber is the one
                        // primary action on the screen, "Link this server".
                        plexUrl === connection.uri && "bg-raised shadow-selected-y",
                      )}
                    >
                      {connection.ok ? (
                        <Check
                          className="mt-0.5 h-3 w-3 shrink-0"
                          aria-hidden="true"
                        />
                      ) : (
                        <X
                          className="mt-0.5 h-3 w-3 shrink-0"
                          aria-hidden="true"
                        />
                      )}
                      <span className="min-w-0">
                        {connection.uri}
                        <span className="ml-1 opacity-70">
                          ({connectionLabel(connection)}
                          {connection.ok ? "" : ", couldn’t reach"})
                        </span>
                      </span>
                    </Button>
                  ))}
                </fieldset>
              </CardContent>
            </Card>
          ))}
        </div>
      </section>

      {/* The common case needs none of this: the first address that answered is already chosen and
          checked. It stays reachable, and opens by itself when discovery found nothing that works. */}
      <details className="group rounded-lg border bg-card" open={needsManualAddress || undefined}>
        <summary className="cursor-pointer px-4 py-3 text-sm font-medium text-muted-foreground">
          Server address
        </summary>
        <div className="space-y-4 border-t px-4 py-4">
          <div className="space-y-2">
            <Label htmlFor={urlId}>Plex server URL</Label>
            <Input
              id={urlId}
              value={plexUrl}
              onChange={(event) => setPlexUrl(event.target.value)}
              placeholder="http://192.168.1.10:32400"
              autoComplete="off"
              className="font-mono"
            />
            <p className="text-sm text-muted-foreground">
              If the secure address won’t connect, use the plain{" "}
              <span className="font-mono">http://</span> address on your home
              network.
            </p>
          </div>
          {checking ? null : (
            <Button
              variant="outline"
              onClick={() => runCheck(plexUrl)}
              disabled={!plexUrl}
            >
              Run checks
            </Button>
          )}
        </div>
      </details>

      {checking ? (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" />
          Checking this server…
        </p>
      ) : null}

      {requiredChecksPass && result ? (
        <Button
          variant="default"
          onClick={() => link.mutate({ url: plexUrl, checked: result })}
          disabled={link.isPending}
        >
          {link.isPending ? (
            <Loader2 className="animate-spin" aria-hidden="true" />
          ) : null}
          Link this server
        </Button>
      ) : null}

      {checkError ? (
        <div className="space-y-3">
          <p className="text-sm text-destructive-text" role="alert">
            {checkError instanceof ApiError
              ? checkError.message
              : "That server didn’t answer. Check the address and try again."}
          </p>
          {/* Signing in again re-mints the token, so the check (and Link) can run. */}
          {sessionLapsed ? (
            <PlexPinButton
              onLinked={() => {
                void queryClient.invalidateQueries({
                  queryKey: queryKeys.session,
                });
                void queryClient.invalidateQueries({
                  queryKey: ["setup", "servers"],
                });
                runCheck(plexUrl);
              }}
            />
          ) : (
            rerunButton
          )}
        </div>
      ) : null}

      {result ? (
        <Card>
          <CardContent className="space-y-3 pt-6">
            <ul className="space-y-2">
              <CheckLine
                label="Plex version"
                check={result.checks.pms_version}
              />
              <CheckLine
                label="Plex Pass"
                check={result.checks.plex_pass}
              />
              <CheckLine
                label="Libraries"
                check={result.checks.libraries}
              />
            </ul>
            <p className="text-sm text-muted-foreground">
              {result.libraries.length} libraries:{" "}
              {result.libraries
                .map(
                  (library) =>
                    `${library.title} (${library.count} ${library.type}s)`,
                )
                .join(", ")}
            </p>
            {!requiredChecksPass ? (
              <div className="space-y-3">
                <p className="text-sm text-destructive-text">
                  Fix the failing check above, then run the checks again.
                </p>
                {rerunButton}
              </div>
            ) : null}
          </CardContent>
        </Card>
      ) : null}

      {link.isError && link.variables.url === plexUrl ? (
        <p className="text-sm text-destructive-text" role="alert">
          {apiErrorMessage(link.error, "Couldn’t link that server. Try again.")}
        </p>
      ) : null}
    </div>
  );
}
