import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, Plus, XCircle } from "lucide-react";
import { useState, type FormEvent } from "react";

import { AssistantPermissionFields, type AssistantAccessRole } from "@/components/assistant-permissions";
import { AssistantAddressForm, TurnOnAssistants } from "@/components/assistants/address-form";
import { ConnectApp } from "@/components/assistants/connect-app";
import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { ErrorState } from "@/components/query-boundary";
import { CopyButton } from "@/components/copy-button";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError, api } from "@/lib/api";
import { isExpiredGrant } from "@/lib/assistant-grants";
import { formatDate, plural, timeAgo } from "@/lib/format";
import { queryKeys, useAssistantStatus, useSaveAssistantAddress } from "@/lib/queries";
import type { AssistantGrant } from "@/lib/types";

function CredentialDialog({ value, expiresAt, onClose }: {
  value: string | null;
  expiresAt: string | null;
  onClose: () => void;
}) {
  return (
    <Dialog open={value !== null} onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent>
        <DialogTitle>Copy this key now</DialogTitle>
        <DialogDescription>It can’t be shown again.</DialogDescription>
        {value && <div className="space-y-3">
          <code className="block break-all rounded-md border bg-muted p-3 font-mono text-xs">{value}</code>
          <CopyButton text={value} label="Copy key" />
          {expiresAt && <p className="text-xs text-muted-foreground">Expires {formatDate(expiresAt)}.</p>}
        </div>}
        <DialogFooter><Button variant="outline" onClick={onClose}>I saved it</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function GrantRow({ grant, issuing, onCredential, onEdit, onRevoke, onRemove }: {
  grant: AssistantGrant;
  /** A key for this connection is on its way. */
  issuing: boolean;
  onCredential: (grant: AssistantGrant) => void;
  onEdit: (grant: AssistantGrant) => void;
  onRevoke: (grant: AssistantGrant) => void;
  onRemove: (grant: AssistantGrant) => void;
}) {
  const revoked = Boolean(grant.revoked_at);
  const expired = isExpiredGrant(grant);
  // A working connection says nothing.
  const status = revoked ? "Disconnected" : expired ? "Expired" : null;
  const access = grant.access_role === "view" ? "View only"
    : grant.full_management ? "Manage Shortlist" : "Manage Shortlist, limited to what the app asked for";
  return <article className="px-4 py-4 sm:px-5">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="font-semibold">{grant.name}</h2>
          {status && <Badge variant="secondary">{status}</Badge>}
        </div>
        <p className="text-sm text-muted-foreground">
          {access}.{" "}
          {grant.last_used_at ? `Used ${timeAgo(grant.last_used_at)}.` : "Never used."}{" "}
          {grant.expires_at ? `Expires ${formatDate(grant.expires_at)}.` : "Never expires."}
          {grant.local_credential_count > 0 && <> <span>{plural(grant.local_credential_count, "key")}</span>.</>}
        </p>
      </div>
      {revoked ? <Button variant="ghost" size="sm" className="text-destructive-text" onClick={() => onRemove(grant)}><XCircle aria-hidden="true" /> Remove</Button> : <div className="flex flex-wrap gap-2">
        {!expired && <Button variant="outline" size="sm" loading={issuing} onClick={() => onCredential(grant)}><KeyRound aria-hidden="true" /> New key</Button>}
        {!expired && <Button variant="outline" size="sm" onClick={() => onEdit(grant)}>Change access</Button>}
        <Button variant="ghost" size="sm" className="text-destructive-text" onClick={() => onRevoke(grant)}><XCircle aria-hidden="true" /> Disconnect</Button>
      </div>}
    </div>
  </article>;
}

/** Where apps connect, with the ways to move it and to turn access off. */
function AddressPanel({ address, setByContainer, hasApps }: { address: string; setByContainer: boolean; hasApps: boolean }) {
  const [editing, setEditing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [moved, setMoved] = useState(false);
  const turnOff = useSaveAssistantAddress();
  return (
    <section aria-labelledby="assistant-address" className="space-y-3 rounded-lg border bg-card p-5 sm:p-6">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <h2 id="assistant-address" className="font-semibold">Address for apps</h2>
          {!editing && <p className="break-all font-mono text-sm">{address}/mcp</p>}
          {setByContainer && <p className="text-sm text-muted-foreground">Set by SHORTLIST_MCP_URL in the container settings.</p>}
        </div>
        {!setByContainer && !editing && (
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" onClick={() => setEditing(true)}>Change address</Button>
            <Button variant="ghost" size="sm" className="text-destructive-text" onClick={() => { turnOff.reset(); setConfirming(true); }}>Turn off</Button>
          </div>
        )}
      </div>
      {editing && <AssistantAddressForm address={address} onSaved={() => { setEditing(false); setMoved(true); }} onCancel={() => setEditing(false)} />}
      {moved && hasApps && <p role="status" className="text-sm text-muted-foreground">Saved. Give each connected app the new address.</p>}
      <Dialog open={confirming} onOpenChange={setConfirming}>
        <DialogContent>
          <DialogTitle>Turn off AI assistants?</DialogTitle>
          <DialogDescription>Connected apps can’t start anything new. What one is doing right now may still finish. Your connections are kept for when you turn it on again.</DialogDescription>
          {turnOff.isError && <MutationAlert error={turnOff.error} fallback="Couldn’t turn it off. Try again." />}
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirming(false)}>Keep it on</Button>
            <Button variant="destructive" loading={turnOff.isPending} onClick={() => turnOff.mutate("")}>Turn off</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}

export function AssistantAccessPage() {
  const queryClient = useQueryClient();
  const status = useAssistantStatus();
  const [connecting, setConnecting] = useState(false);
  const grants = useQuery({
    queryKey: queryKeys.assistantGrants,
    queryFn: api.getAssistantGrants,
    enabled: status.data?.enabled === true,
    // An app that signs in makes its own connection, from another tab.
    refetchInterval: connecting ? 5_000 : false,
  });
  const [role, setRole] = useState<AssistantAccessRole>("manage");
  // Kept open once it shows: the first key arrives with the first connection, and must not vanish with the empty list.
  if (grants.data?.length === 0 && !connecting) setConnecting(true);
  const [editing, setEditing] = useState<AssistantGrant | null>(null);
  const [credential, setCredential] = useState<{ value: string; expiresAt: string } | null>(null);
  const [revokeTarget, setRevokeTarget] = useState<AssistantGrant | null>(null);
  const [removeTarget, setRemoveTarget] = useState<AssistantGrant | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const update = useMutation({
    mutationFn: (grant: AssistantGrant) => api.updateAssistantGrant(grant.id, {
      expected_revision: grant.revision,
      access_role: role,
    }),
    onSuccess: () => {
      setEditing(null);
      setNotice("Saved. Connected assistants must reconnect to get new permissions.");
      void queryClient.invalidateQueries({ queryKey: queryKeys.assistantGrants });
    },
  });
  const issue = useMutation({
    mutationFn: (grant: AssistantGrant) => api.issueAssistantCredential(grant.id),
    onSuccess: (created) => {
      setCredential({ value: created.credential, expiresAt: created.expires_at });
      void queryClient.invalidateQueries({ queryKey: queryKeys.assistantGrants });
    },
  });
  const revoke = useMutation({
    mutationFn: (grant: AssistantGrant) => api.revokeAssistantGrant(grant.id),
    onSuccess: () => { setRevokeTarget(null); void queryClient.invalidateQueries({ queryKey: queryKeys.assistantGrants }); },
  });
  const remove = useMutation({
    mutationFn: (grant: AssistantGrant) => api.removeAssistantGrant(grant.id),
    onSuccess: () => { setRemoveTarget(null); void queryClient.invalidateQueries({ queryKey: queryKeys.assistantGrants }); },
  });

  // Opening a form or dialog starts it clean: its last attempt's error is not news any more.
  function beginRevoke(grant: AssistantGrant) {
    revoke.reset();
    setRevokeTarget(grant);
  }
  function beginRemove(grant: AssistantGrant) {
    remove.reset();
    setRemoveTarget(grant);
  }
  function beginEdit(grant: AssistantGrant) {
    setEditing(grant);
    setRole(grant.access_role);
    setNotice(null);
    update.reset();
  }
  function submitEdit(event: FormEvent) {
    event.preventDefault();
    if (editing) update.mutate(editing);
  }

  if (status.isPending) return <div><Skeleton className="h-96" /></div>;
  // A failed refresh keeps what is on screen: a key shown there can't be shown again.
  if (!status.data) return <div><ErrorState error={status.error} onRetry={() => void status.refetch()} /></div>;

  return <div>
    <PageHeader
      title="AI assistants"
      subtitle="Let an AI app such as Claude Code or Codex add rows, change settings and start runs for you."
      actions={grants.data?.length && !connecting && !editing ? <Button onClick={() => setConnecting(true)}><Plus aria-hidden="true" /> Connect an app</Button> : undefined}
    />
    <CredentialDialog value={credential?.value ?? null} expiresAt={credential?.expiresAt ?? null} onClose={() => setCredential(null)} />
    <Dialog open={revokeTarget !== null} onOpenChange={(open) => { if (!open) setRevokeTarget(null); }}>
      <DialogContent>
        <DialogTitle>Disconnect {revokeTarget?.name}?</DialogTitle>
        <DialogDescription>
          {revokeTarget && isExpiredGrant(revokeTarget)
            ? "It has expired, so it has no access now. Disconnect it, then you can remove it from this list."
            : "Its access stops immediately. Rows and schedules are unchanged."}
        </DialogDescription>
        {revoke.isError && <MutationAlert error={revoke.error} fallback="Couldn’t disconnect it. Try again." />}
        <DialogFooter>
          <Button variant="outline" onClick={() => setRevokeTarget(null)}>Keep connection</Button>
          <Button variant="destructive" loading={revoke.isPending} onClick={() => revokeTarget && revoke.mutate(revokeTarget)}>Disconnect</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
    <Dialog open={removeTarget !== null} onOpenChange={(open) => { if (!open) setRemoveTarget(null); }}>
      <DialogContent>
        <DialogTitle>Remove disconnected connection?</DialogTitle>
        <DialogDescription>Deletes this connection. Activity history is kept.</DialogDescription>
        {remove.isError && <MutationAlert error={remove.error} fallback="Couldn’t remove it. Try again." />}
        <DialogFooter>
          <Button variant="outline" onClick={() => setRemoveTarget(null)}>Keep connection</Button>
          <Button variant="destructive" loading={remove.isPending} onClick={() => removeTarget && remove.mutate(removeTarget)}>Remove connection</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>

    {!status.data.enabled ? (
      <section className="space-y-4 rounded-lg border bg-card p-5 sm:p-6">
        <p className="max-w-prose text-sm">Check the address, then turn it on. Nothing can connect until you add an app.</p>
        <TurnOnAssistants error={status.data.configuration_error} setByContainer={status.data.set_by_container} />
      </section>
    ) : <div className="space-y-6">
      <AddressPanel address={status.data.address!} setByContainer={status.data.set_by_container} hasApps={(grants.data?.length ?? 0) > 0} />
      {grants.isPending ? <Skeleton className="h-64" /> : !grants.data ? <ErrorState error={grants.error} onRetry={() => void grants.refetch()} /> : <>
      {connecting && <ConnectApp mcpUrl={status.data.resource!} signIn={status.data.sign_in} onClose={grants.data.length > 0 ? () => setConnecting(false) : undefined} />}
      {grants.data.length > 0 && <div className="divide-y rounded-xl border bg-card">
      {grants.data.map((grant) => editing?.id === grant.id ? <form key={grant.id} onSubmit={submitEdit} className="space-y-5 px-4 py-5 sm:px-5">
        <div className="space-y-1"><h2 className="font-semibold">Change access for {grant.name}</h2><p className="text-sm text-muted-foreground">Saving gives this connection every permission at the level you pick. Its expiry stays the same. An app that signed in through your browser must reconnect to get them.</p></div>
        <AssistantPermissionFields role={role} setRole={setRole} />
        {update.isError && (update.error instanceof ApiError && update.error.status === 409 ? <div role="alert" className="space-y-2 text-sm text-destructive-text"><p>This connection changed elsewhere. Reload it before continuing.</p><Button type="button" variant="outline" onClick={() => { setEditing(null); void grants.refetch(); }}>Reload connection</Button></div> : <MutationAlert error={update.error} fallback="Couldn’t update this connection. Try again." />)}
        <div className="flex flex-wrap justify-end gap-2 border-t pt-4"><Button type="button" variant="outline" onClick={() => setEditing(null)} disabled={update.isPending}>Cancel</Button><Button type="submit" loading={update.isPending} disabled={role === grant.access_role && grant.full_management}>Save access</Button></div>
      </form> : <GrantRow key={grant.id} grant={grant} issuing={issue.isPending && issue.variables?.id === grant.id} onCredential={(value) => issue.mutate(value)} onEdit={beginEdit} onRevoke={beginRevoke} onRemove={beginRemove} />)}
      </div>}
      </>}
    </div>}
    {notice && <p role="status" className="mt-4 text-sm text-muted-foreground">{notice}</p>}
    {issue.isError && <MutationAlert error={issue.error} fallback="Couldn’t create a key. Try again." className="mt-4" />}
  </div>;
}
