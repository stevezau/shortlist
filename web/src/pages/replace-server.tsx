import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, Loader2 } from "lucide-react";
import { useId, useState } from "react";
import { Link } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { PlexPinButton } from "@/components/plex-pin-button";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { plural } from "@/lib/format";
import { queryKeys, useSession } from "@/lib/queries";
import type { PlexServer, ReplaceResult } from "@/lib/types";

type OwnedServer = PlexServer & { machine_id: string };

/** A server Shortlist can move to: owned by this account, and not the one it uses now. */
function canReplaceWith(server: PlexServer): server is OwnedServer {
  return server.owned && !server.linked && server.machine_id !== null;
}

function firstWorking(server: OwnedServer | undefined): string {
  return server?.connections.find((connection) => connection.ok)?.uri ?? "";
}

/** What connecting costs, from the dry run. */
function Preview({ result }: { result: ReplaceResult }) {
  const missing = result.libraries_missing;
  const switchedOff = result.rows_switched_off;
  const people = result.people_without_access;
  return (
    <div className="space-y-2 border-y py-3 text-sm [overflow-wrap:anywhere]">
      {missing.length === 0 ? (
        <p>Every library your rows use is on this server.</p>
      ) : (
        <p className="text-warning">
          Not on this server: {missing.join(", ")}.
          {switchedOff.length > 0 && ` These rows will be switched off: ${switchedOff.join(", ")}.`}
        </p>
      )}
      {/* A trailer row goes off even with every library there. */}
      {missing.length === 0 && switchedOff.length > 0 && (
        <p className="text-warning">These rows will be switched off: {switchedOff.join(", ")}.</p>
      )}
      {people.length > 0 && (
        <p className="text-warning">
          {plural(people.length, "person", "people")} can&rsquo;t open this server yet: {people.join(", ")}. Share it
          with them in Plex first, or Shortlist may switch them off.
        </p>
      )}
      {result.rows_off > 0 && (
        <p className="text-muted-foreground">
          {plural(result.rows_off, "row")} {result.rows_off === 1 ? "is" : "are"} already off. Turn{" "}
          {result.rows_off === 1 ? "it" : "them"} on under Rows afterwards.
        </p>
      )}
    </div>
  );
}

/** Pick the new server, see what would be lost, then connect it. */
function ReplaceForm({
  servers,
  accountId,
  onDone,
}: {
  servers: OwnedServer[];
  accountId: number;
  onDone: (serverName: string, rowsOff: boolean) => void;
}) {
  const queryClient = useQueryClient();
  const urlId = useId();
  const groupName = useId();
  const [chosen, setChosen] = useState<string | null>(null);
  // Null until the owner types, so the discovered address shows. `left` is what the preview checks: the typed
  // address only once the field is left, so no request goes out per keystroke.
  const [typed, setTyped] = useState<string | null>(null);
  const [left, setLeft] = useState<string | null>(null);

  const server = servers.find((s) => s.machine_id === chosen) ?? servers[0]!;
  const address = typed ?? firstWorking(server);
  const checked = left ?? firstWorking(server);
  const request = { machine_id: server.machine_id, owner_account_id: accountId };

  const connect = useMutation({
    mutationFn: ({ url }: { url: string; name: string }) =>
      api.replaceServer({ ...request, plex_url: url, dry_run: false }),
    onSuccess: (result, { name }) => {
      onDone(name, result.rows_off + result.rows_switched_off.length > 0);
      // Everything read from the old server is stale. The preview is left alone: asked again it would be
      // refused, since this server is now the linked one.
      void queryClient.invalidateQueries({ predicate: (query) => query.queryKey[1] !== "replace-preview" });
    },
  });
  const preview = useQuery({
    queryKey: queryKeys.replacePreview(server.machine_id, checked),
    queryFn: () => api.replaceServer({ ...request, plex_url: checked, dry_run: true }),
    enabled: checked !== "" && !connect.isSuccess,
    gcTime: 0,
    refetchOnWindowFocus: false,
    retry: false,
  });

  const current = address.trim() === checked;
  const leave = () => setLeft(address.trim());

  return (
    <Card>
      <CardContent className="space-y-4 pt-6">
        <fieldset className="space-y-2" disabled={connect.isPending}>
          <legend className="mb-2 text-sm font-medium">New server</legend>
          <div className="divide-y rounded-lg border">
            {servers.map((option) => (
              <label key={option.machine_id} className="flex cursor-pointer items-start gap-3 px-3 py-3 text-sm">
                <input
                  type="radio"
                  name={groupName}
                  checked={option.machine_id === server.machine_id}
                  onChange={() => {
                    setChosen(option.machine_id);
                    setTyped(null);
                    setLeft(null);
                    connect.reset();
                  }}
                  className="mt-0.5 h-4 w-4 shrink-0 accent-primary"
                />
                <span className="min-w-0 [overflow-wrap:anywhere]">
                  <span className="font-medium">{option.name}</span>{" "}
                  <span className="text-xs text-muted-foreground">{option.version}</span>
                </span>
              </label>
            ))}
          </div>
        </fieldset>

        <div className="space-y-2">
          <Label htmlFor={urlId}>Server address</Label>
          <Input
            id={urlId}
            value={address}
            onChange={(event) => {
              setTyped(event.target.value);
              connect.reset();
            }}
            onBlur={leave}
            onKeyDown={(event) => {
              if (event.key === "Enter") leave();
            }}
            disabled={connect.isPending}
            placeholder="http://192.168.1.10:32400"
            autoComplete="off"
            spellCheck={false}
            className="max-w-xl font-mono"
          />
          {firstWorking(server) === "" && (
            <p className="text-sm text-muted-foreground">
              Shortlist couldn&rsquo;t reach any address Plex lists for this server. Type its address on your network.
            </p>
          )}
        </div>

        {current && checked !== "" && preview.isPending && (
          <div role="status" className="space-y-2 border-y py-3 text-sm">
            <p className="text-muted-foreground">Checking this server…</p>
            <Skeleton className="h-4 w-3/4" />
          </div>
        )}
        {current && preview.isError && (
          <MutationAlert
            error={preview.error}
            fallback="Couldn’t check that server. Check the address and try again."
            onRetry={() => void preview.refetch()}
            retryDisabled={preview.isFetching}
          />
        )}
        {current && preview.data && <Preview result={preview.data} />}

        {connect.isError && (
          <MutationAlert error={connect.error} fallback="Couldn’t connect that server. Try again." />
        )}

        <div className="flex flex-wrap items-center gap-3">
          <Button
            disabled={!current || !preview.isSuccess || connect.isPending}
            onClick={() => connect.mutate({ url: checked, name: server.name })}
          >
            {connect.isPending && <Loader2 className="animate-spin" aria-hidden="true" />}
            Connect this server
          </Button>
          <p className="text-sm text-muted-foreground">A backup is saved first.</p>
        </div>
      </CardContent>
    </Card>
  );
}

export function ReplaceServerPage() {
  const queryClient = useQueryClient();
  const accountId = useSession().data?.account_id;
  const [connected, setConnected] = useState<{ name: string; rowsOff: boolean } | null>(null);
  const servers = useQuery({
    queryKey: queryKeys.setupServers,
    queryFn: api.getServers,
    enabled: connected === null,
    refetchOnWindowFocus: false,
  });
  const options = servers.data?.filter(canReplaceWith);

  return (
    <div className="space-y-6">
      <PageHeader
        title={
          <>
            <Link to="/settings" className="font-normal text-muted-foreground hover:text-foreground">
              Settings
            </Link>
            <span className="font-normal text-faint-foreground">{" / "}</span>
            Connect a replacement Plex server
          </>
        }
        subtitle="The old server can be gone. Shortlist keeps your rows, people, settings and watch history, and builds the rows again on the new server."
      />

      {connected !== null ? (
        <Card>
          <CardContent className="space-y-3 pt-6">
            <p className="flex items-start gap-2 text-lg font-medium text-success [overflow-wrap:anywhere]">
              <Check className="mt-1 shrink-0" aria-hidden="true" />
              Connected to {connected.name}. Your rows are built on the next run.
              {connected.rowsOff && " Turn on any that are off under Rows."}
            </p>
            <div className="flex flex-wrap gap-2 pt-1">
              <Button asChild>
                <Link to="/rows">Go to Rows</Link>
              </Button>
              <Button asChild variant="outline">
                <Link to="/">Go to dashboard</Link>
              </Button>
            </div>
          </CardContent>
        </Card>
      ) : servers.isError ? (
        <div className="space-y-3">
          <MutationAlert
            error={servers.error}
            fallback="Couldn’t get your servers from plex.tv. Try again."
            onRetry={() => void servers.refetch()}
            retryDisabled={servers.isFetching}
          />
          <p className="text-sm text-muted-foreground">If it keeps failing, sign in with Plex again.</p>
          <div className="max-w-sm">
            <PlexPinButton
              onLinked={() => {
                void queryClient.invalidateQueries({ queryKey: queryKeys.session });
                void queryClient.invalidateQueries({ queryKey: queryKeys.setupServers });
              }}
            />
          </div>
        </div>
      ) : options === undefined || accountId == null ? (
        <div role="status" className="space-y-2 text-sm">
          <p className="text-muted-foreground">Finding your servers…</p>
          <Skeleton className="h-24 w-full" />
        </div>
      ) : options.length === 0 ? (
        <Card>
          <CardContent className="space-y-3 pt-6">
            <p className="text-sm">
              Plex lists no other server that you own. Sign in to Plex on the new server first, then try again.
            </p>
            <Button variant="outline" onClick={() => void servers.refetch()} disabled={servers.isFetching}>
              Try again
            </Button>
          </CardContent>
        </Card>
      ) : (
        <ReplaceForm
          servers={options}
          accountId={accountId}
          onDone={(name, rowsOff) => setConnected({ name, rowsOff })}
        />
      )}
    </div>
  );
}
