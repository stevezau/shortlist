import {
  Eye,
  EyeOff,
  KeyRound,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { useRef, useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { CopyButton } from "@/components/copy-button";
import { Button } from "@/components/ui/button";
import { SettingsPanel } from "@/components/settings/section-layout";
import { Dialog, DialogContent, DialogTitle, DialogDescription, DialogFooter } from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { apiUrl } from "@/lib/api";
import { formatDate, timeAgo } from "@/lib/format";
import {
  useApiToken,
  useCreateApiToken,
  useRevokeApiToken,
} from "@/lib/queries";

/** The active token, masked by default with a show/hide toggle and copy — like Sonarr/Radarr. */
function TokenField({ token }: { token: string }) {
  const [shown, setShown] = useState(false);
  return (
    <div className="flex flex-wrap items-center gap-2">
      <code className="flex-1 break-all rounded bg-muted px-2 py-1.5 font-mono text-xs">
        {shown ? token : "•".repeat(Math.min(token.length, 40))}
      </code>
      <Button
        type="button"
        variant="outline"
        size="sm"
        aria-pressed={shown}
        onClick={() => setShown((s) => !s)}
      >
        {shown ? <EyeOff aria-hidden="true" /> : <Eye aria-hidden="true" />}
        {shown ? "Hide" : "Show"}
      </Button>
      <CopyButton text={token} />
    </div>
  );
}

/**
 * Generate a personal API token so scripts can call Shortlist's API without the browser login.
 * The token is stored encrypted and stays revealable here (show/copy any time); regenerating or
 * revoking invalidates the old one immediately.
 */
export function ApiAccessCard() {
  const [confirm, setConfirm] = useState<"regenerate" | "revoke" | null>(null);
  const confirmTrigger = useRef<HTMLButtonElement | null>(null);
  const status = useApiToken();
  const create = useCreateApiToken();
  const revoke = useRevokeApiToken();

  const token = status.data?.token ?? null;
  const enabled = status.data?.enabled ?? false;
  // Absolute, because the command is pasted into a terminal: `apiUrl` alone is a path when the app
  // serves its own API.
  const exampleUrl = new URL(apiUrl("/api/runs"), window.location.origin).href;

  // Each action drops the other's failure, which would otherwise outlive what replaced it.
  const createToken = () => {
    revoke.reset();
    create.mutate();
  };
  const revokeToken = () => {
    create.reset();
    revoke.mutate();
  };

  return (
    <section id="api-access" aria-labelledby="api-access-heading" className="scroll-mt-32 space-y-3 md:scroll-mt-8">
      <h2 id="api-access-heading" className="text-lg font-semibold tracking-tight">
        API access
      </h2>
      <Dialog open={confirm !== null} onOpenChange={(open) => { if (!open) setConfirm(null); }}>
        <DialogContent onCloseAutoFocus={(event) => { event.preventDefault(); confirmTrigger.current?.focus(); }}>
          <DialogTitle>{confirm === "regenerate" ? "Replace the API token?" : "Revoke the API token?"}</DialogTitle>
          <DialogDescription>Scripts using the current token will stop working immediately. {confirm === "regenerate" ? "Update them with the new token." : ""}</DialogDescription>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirm(null)}>Keep current token</Button>
            <Button variant={confirm === "revoke" ? "destructive" : "default"} onClick={() => {
              if (confirm === "regenerate") createToken(); else revokeToken();
              setConfirm(null);
            }}>{confirm === "regenerate" ? "Replace token" : "Revoke token"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
      <SettingsPanel>
        <div className="space-y-4 px-4 py-4 sm:px-5">
          <p className="text-sm text-muted-foreground">
            Generate a personal token to call Shortlist’s API from a script.
            <br />
            Send it as a header:{" "}
            <code className="rounded bg-muted px-1 py-0.5 text-xs">
              Authorization: Bearer &lt;token&gt;
            </code>
            .
            <br />
            The token has your full access. Keep it secret.
          </p>

          {status.isLoading ? (
            <Skeleton className="h-9 w-40" />
          ) : status.isError ? (
            /* NOT the "Generate token" fallback. `status.data?.token ?? null` makes a failed fetch
               look exactly like "no token exists yet", so the card offered a Generate button that
               would have silently REPLACED a working token — invalidating every script using it,
               presented as a first-time setup step. Failing closed here costs one retry; failing
               open costs an integration nobody knows they broke. */
            <div className="space-y-2">
              <p className="text-sm text-destructive-text" role="alert">
                Couldn&rsquo;t check whether an API token exists. Nothing has
                been changed.
              </p>
              <Button
                variant="outline"
                size="sm"
                onClick={() => status.refetch()}
              >
                Try again
              </Button>
            </div>
          ) : enabled && token ? (
            <div className="space-y-3">
              <TokenField token={token} />
              {status.data?.created_at && (
                <p
                  className="text-xs text-muted-foreground"
                  title={formatDate(status.data.created_at)}
                >
                  Created {timeAgo(status.data.created_at)}.
                </p>
              )}
              <div className="flex flex-wrap gap-2">
                <Button
                  variant="outline"
                  onClick={(event) => { confirmTrigger.current = event.currentTarget; setConfirm("regenerate"); }}
                  loading={create.isPending}
                >
                  {!create.isPending && <RefreshCw aria-hidden="true" />}
                  Regenerate
                </Button>
                <Button
                  variant="ghost"
                  className="text-destructive-text hover:text-destructive-text"
                  onClick={(event) => { confirmTrigger.current = event.currentTarget; setConfirm("revoke"); }}
                  loading={revoke.isPending}
                >
                  {!revoke.isPending && <Trash2 aria-hidden="true" />}
                  Revoke
                </Button>
              </div>
            </div>
          ) : (
            <div className="space-y-2">
              {status.data?.unreadable === true && (
                <p className="text-sm text-destructive-text" role="alert">
                  The saved token can&rsquo;t be read because <code>secret.key</code> changed. Generate a new one, or
                  put the old <code>secret.key</code> back.
                </p>
              )}
              <Button onClick={createToken} loading={create.isPending}>
                {!create.isPending && <KeyRound aria-hidden="true" />}
                Generate token
              </Button>
            </div>
          )}

          {create.isError && (
            <MutationAlert error={create.error} fallback="Couldn’t update the token. Try again." onRetry={createToken} />
          )}
          {revoke.isError && (
            <MutationAlert error={revoke.error} fallback="Couldn’t update the token. Try again." onRetry={revokeToken} />
          )}

          {/* A ready-to-run example so it's obvious how to use the token. */}
          <div className="space-y-1.5">
            <p className="text-xs font-medium text-muted-foreground">Example</p>
            <div className="flex items-start gap-2">
              <code className="flex-1 break-all rounded bg-muted px-2 py-1.5 font-mono text-xs">
                curl -H "Authorization: Bearer &lt;token&gt;" {exampleUrl}
              </code>
              <CopyButton
                text={`curl -H "Authorization: Bearer <token>" ${exampleUrl}`}
              />
            </div>
          </div>
        </div>
      </SettingsPanel>
    </section>
  );
}
