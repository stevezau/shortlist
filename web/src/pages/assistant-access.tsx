import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Info, KeyRound, Link2, Plus, ShieldCheck, TriangleAlert, XCircle } from "lucide-react";
import { useState, type FormEvent } from "react";

import { AssistantPermissionFields, type AssistantAccessRole } from "@/components/assistant-permissions";
import { MutationAlert } from "@/components/mutation-alert";
import { PageHeader } from "@/components/page-header";
import { EmptyState, ErrorState } from "@/components/query-boundary";
import { CopyButton } from "@/components/copy-button";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { ApiError, api } from "@/lib/api";
import { isExpiredGrant } from "@/lib/assistant-grants";
import { formatDate, plural, timeAgo } from "@/lib/format";
import { queryKeys } from "@/lib/queries";
import { DOCS_ASSISTANT_URL } from "@/lib/support";
import type { AssistantGrant } from "@/lib/types";

/** A new local connection's client id. `crypto.randomUUID` exists only on HTTPS and loopback pages, and
 *  the app is served over plain HTTP too; `getRandomValues` works on both. */
function localClientId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return `local-${Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("")}`;
}

function CredentialDialog({ value, expiresAt, onClose }: {
  value: string | null;
  expiresAt: string | null;
  onClose: () => void;
}) {
  return (
    <Dialog open={value !== null} onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent>
        <DialogTitle>Copy this credential now</DialogTitle>
        <DialogDescription>It can’t be shown again.</DialogDescription>
        {value && <div className="space-y-3">
          <code className="block break-all rounded-md border bg-muted p-3 font-mono text-xs">{value}</code>
          <CopyButton text={value} label="Copy credential" />
          {expiresAt && <p className="text-xs text-muted-foreground">Expires {formatDate(expiresAt)}.</p>}
        </div>}
        <DialogFooter><Button variant="outline" onClick={onClose}>I saved it</Button></DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function GrantRow({ grant, issuing, onCredential, onEdit, onRevoke, onRemove }: {
  grant: AssistantGrant;
  /** A credential for this connection is on its way. */
  issuing: boolean;
  onCredential: (grant: AssistantGrant) => void;
  onEdit: (grant: AssistantGrant) => void;
  onRevoke: (grant: AssistantGrant) => void;
  onRemove: (grant: AssistantGrant) => void;
}) {
  const revoked = Boolean(grant.revoked_at);
  const expired = isExpiredGrant(grant);
  const blocked = grant.requires_access_approval === true;
  const status = revoked ? "Disconnected" : expired ? "Expired" : blocked ? "Approval required" : "Active";
  const access = grant.access_role === "view" ? "View only" : grant.access_role === "manage"
    ? (grant.full_management ? "Manage Shortlist" : "Manage Shortlist, limited to what the app asked for") : "Existing access";
  return <article className="rounded-lg border bg-card px-4 py-4 sm:px-5">
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="min-w-0 space-y-1">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="font-semibold">{grant.name}</h2>
          <Badge variant={revoked || expired ? "secondary" : blocked ? "warning" : "success"}>{status}</Badge>
        </div>
        <p className="text-sm text-muted-foreground">
          {access}.{" "}
          {grant.last_used_at ? `Used ${timeAgo(grant.last_used_at)}.` : "Never used."}{" "}
          {grant.expires_at ? `Expires ${formatDate(grant.expires_at)}.` : "Never expires."}
        </p>
        <p className="text-xs text-muted-foreground">{plural(grant.local_credential_count, "local credential")}</p>
      </div>
      {revoked ? <Button variant="ghost" size="sm" className="text-destructive-text" onClick={() => onRemove(grant)}><XCircle aria-hidden="true" /> Remove</Button> : <div className="flex flex-wrap gap-2">
        {!blocked && !expired && <Button variant="outline" size="sm" loading={issuing} onClick={() => onCredential(grant)}><KeyRound aria-hidden="true" /> New local credential</Button>}
        {!expired && <Button variant="outline" size="sm" onClick={() => onEdit(grant)}>Change access</Button>}
        <Button variant="ghost" size="sm" className="text-destructive-text" onClick={() => onRevoke(grant)}><XCircle aria-hidden="true" /> Disconnect</Button>
      </div>}
    </div>
    {!grant.access_role && !revoked && !expired && <p className="mt-3 text-xs text-muted-foreground">Its existing permissions remain in force until you choose and save a new access level.</p>}
  </article>;
}

/** Assistant access is optional, so "off" is a neutral note; only a real configuration error warns. */
function AssistantsOff({ error }: { error: string | null }) {
  const Icon = error ? TriangleAlert : Info;
  return <div className="rounded-lg border bg-card p-5"><div className="flex items-start gap-3">
    <Icon aria-hidden="true" className={error ? "mt-0.5 h-5 w-5 shrink-0 text-warning" : "mt-0.5 h-5 w-5 shrink-0 text-muted-foreground"} />
    <div className="space-y-2">
      <h2 className="font-semibold">AI assistants aren’t set up</h2>
      {error && <p className="max-w-prose text-sm">{error}</p>}
      <p className="max-w-prose text-sm text-muted-foreground">
        To turn it on, give Shortlist its public web address in the container setting{" "}
        <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">SHORTLIST_MCP_URL</code>{" "}
        (that address followed by <code className="rounded bg-muted px-1 py-0.5 font-mono text-xs">/mcp</code>), then restart it. The{" "}
        <a href={DOCS_ASSISTANT_URL} target="_blank" rel="noopener noreferrer" className="font-medium text-foreground underline underline-offset-4 hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">setup guide</a>{" "}
        has the steps.
      </p>
    </div>
  </div></div>;
}

export function AssistantAccessPage() {
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: queryKeys.assistantStatus, queryFn: api.getAssistantStatus });
  const grants = useQuery({ queryKey: queryKeys.assistantGrants, queryFn: api.getAssistantGrants, enabled: status.data?.enabled === true });
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [role, setRole] = useState<AssistantAccessRole | null>("manage");
  const [editing, setEditing] = useState<AssistantGrant | null>(null);
  const [credential, setCredential] = useState<{ value: string; expiresAt: string } | null>(null);
  const [revokeTarget, setRevokeTarget] = useState<AssistantGrant | null>(null);
  const [removeTarget, setRemoveTarget] = useState<AssistantGrant | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const create = useMutation({
    mutationFn: () => api.createAssistantGrant({
      client_id: localClientId(),
      name: name.trim(),
      preset: "owner_automation",
      access_role: role ?? "manage",
    }),
    onSuccess: () => {
      setCreating(false);
      setName("");
      setRole("manage");
      void queryClient.invalidateQueries({ queryKey: queryKeys.assistantGrants });
    },
  });
  const update = useMutation({
    mutationFn: (grant: AssistantGrant) => api.updateAssistantGrant(grant.id, {
      expected_revision: grant.revision,
      access_role: role ?? "view",
    }),
    onSuccess: () => {
      setEditing(null);
      setNotice("Saved. Connected assistants must reconnect to get new permissions.");
      void queryClient.invalidateQueries({ queryKey: queryKeys.assistantGrants });
    },
  });
  const issue = useMutation({
    mutationFn: (grant: AssistantGrant) => api.issueAssistantCredential(grant.id, 90),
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
  function beginCreate() {
    create.reset();
    setCreating(true);
  }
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
    setRole(grant.access_role ?? null);
    setNotice(null);
    update.reset();
  }
  function submitCreate(event: FormEvent) {
    event.preventDefault();
    if (name.trim()) create.mutate();
  }
  function submitEdit(event: FormEvent) {
    event.preventDefault();
    if (editing && role) update.mutate(editing);
  }

  if (status.isPending) return <div><Skeleton className="h-96" /></div>;
  if (status.isError) return <div><ErrorState error={status.error} onRetry={() => void status.refetch()} /></div>;

  return <div>
    <PageHeader
      title="AI assistants"
      subtitle="Connect ChatGPT, Claude or Codex to manage Shortlist with your approval."
      actions={status.data.enabled && !creating && !editing ? <Button onClick={() => { setRole("manage"); beginCreate(); }}><Plus aria-hidden="true" /> New connection</Button> : undefined}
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

    {!status.data.enabled ? <AssistantsOff error={status.data.configuration_error} /> : creating ? <form onSubmit={submitCreate} className="max-w-2xl space-y-5 rounded-lg border bg-card p-5 sm:p-6">
      <div className="space-y-2"><label htmlFor="assistant-name" className="block font-semibold">Connection name</label><Input id="assistant-name" value={name} onChange={(event) => setName(event.target.value)} placeholder="My assistant" autoFocus maxLength={255} required /><p className="text-xs text-muted-foreground">Name the app or device so you can recognize it later.</p></div>
      <AssistantPermissionFields role={role} setRole={setRole} />
      {create.isError && <MutationAlert error={create.error} fallback="Couldn’t create this connection. Try again." />}
      <div className="flex flex-wrap justify-end gap-2 border-t pt-4"><Button type="button" variant="outline" onClick={() => setCreating(false)}>Cancel</Button><Button type="submit" loading={create.isPending} disabled={!name.trim()}><ShieldCheck aria-hidden="true" /> Connect</Button></div>
    </form> : grants.isPending ? <Skeleton className="h-64" /> : grants.isError ? <ErrorState error={grants.error} onRetry={() => void grants.refetch()} /> : grants.data.length === 0 ? <EmptyState icon={Link2} title="No assistant connections" hint="Connect an assistant, then issue a local credential or approve its sign-in." action={<Button onClick={beginCreate}><Plus aria-hidden="true" /> New connection</Button>} /> : <div className="space-y-3">
      {grants.data.map((grant) => editing?.id === grant.id ? <form key={grant.id} onSubmit={submitEdit} className="space-y-5 rounded-lg border bg-card px-4 py-5 sm:px-5">
        <div className="space-y-1"><h2 className="font-semibold">Change access for {grant.name}</h2><p className="text-sm text-muted-foreground">Saving grants the selected level's current permissions, even if this connection has limited client access. Expiry and past usage stay as they are. OAuth clients must reconnect to request newly available permissions.</p></div>
        <AssistantPermissionFields role={role} setRole={setRole} />
        {update.isError && (update.error instanceof ApiError && update.error.status === 409 ? <div role="alert" className="space-y-2 text-sm text-destructive-text"><p>This connection changed elsewhere. Reload it before continuing.</p><Button type="button" variant="outline" onClick={() => { setEditing(null); void grants.refetch(); }}>Reload connection</Button></div> : <MutationAlert error={update.error} fallback="Couldn’t update this connection. Try again." />)}
        <div className="flex flex-wrap justify-end gap-2 border-t pt-4"><Button type="button" variant="outline" onClick={() => setEditing(null)} disabled={update.isPending}>Cancel</Button><Button type="submit" loading={update.isPending} disabled={!role || (role === grant.access_role && grant.full_management)}>Save access</Button></div>
      </form> : <GrantRow key={grant.id} grant={grant} issuing={issue.isPending && issue.variables?.id === grant.id} onCredential={(value) => issue.mutate(value)} onEdit={beginEdit} onRevoke={beginRevoke} onRemove={beginRemove} />)}
    </div>}
    {notice && <p role="status" className="mt-4 text-sm text-muted-foreground">{notice}</p>}
    {issue.isError && <MutationAlert error={issue.error} fallback="Couldn’t create a credential. Try again." className="mt-4" />}
  </div>;
}
