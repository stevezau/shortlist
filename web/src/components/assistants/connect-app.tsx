import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRef, useState } from "react";

import { AssistantPermissionFields, type AssistantAccessRole } from "@/components/assistant-permissions";
import { CopyButton } from "@/components/copy-button";
import { Segmented } from "@/components/fields/segmented";
import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api } from "@/lib/api";
import { ASSISTANT_APPS, keyCommand, signInCommand, type AssistantAppId, type PasteStep } from "@/lib/assistant-apps";
import { formatDate } from "@/lib/format";
import { queryKeys } from "@/lib/queries";
import { DOCS_ASSISTANT_URL } from "@/lib/support";
import { textLinkClass } from "@/lib/text-link";
import type { AssistantCredentialCreated } from "@/lib/types";

/** A new connection's client id. `crypto.randomUUID` exists only on HTTPS and loopback pages, and the app is served
 *  over plain HTTP too; `getRandomValues` works on both. */
function localClientId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return `local-${Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("")}`;
}

function Paste({ step, label = "Copy" }: { step: PasteStep; label?: string }) {
  return (
    <div className="space-y-2">
      <p className="text-sm">{step.where}</p>
      <pre className="whitespace-pre-wrap break-all rounded-md border bg-muted p-3 font-mono text-xs">{step.text}</pre>
      <CopyButton text={step.text} label={label} />
    </div>
  );
}

/** Choose what an app may do, get a key for it, and the exact text to paste. */
function WithKey({ app, appName, mcpUrl }: { app: AssistantAppId; appName: string; mcpUrl: string }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState(app === "other" ? "" : appName);
  const [role, setRole] = useState<AssistantAccessRole>("manage");
  // The connection a failed key belongs to, so that trying again doesn't make a second one.
  const made = useRef<string>(undefined);
  const create = useMutation({
    mutationFn: async (): Promise<AssistantCredentialCreated> => {
      made.current ??= (
        await api.createAssistantGrant({ client_id: localClientId(), name: name.trim(), access_role: role })
      ).id;
      return api.issueAssistantCredential(made.current);
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: queryKeys.assistantGrants }),
  });

  if (create.data) {
    const { credential, expires_at } = create.data;
    const step = keyCommand(app, mcpUrl, credential);
    return (
      <div className="space-y-4">
        {step ? (
          <Paste step={step} />
        ) : (
          <>
            <Paste step={{ where: "Give the app this address.", text: mcpUrl }} label="Copy address" />
            <Paste step={{ where: "Then this key, as its bearer token.", text: credential }} label="Copy key" />
          </>
        )}
        <p className="text-sm text-muted-foreground">
          Copy it now: the key can’t be shown again. It stops working on {formatDate(expires_at)}.
        </p>
      </div>
    );
  }

  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        if (name.trim()) create.mutate();
      }}
    >
      {app === "other" && (
        <div className="space-y-2">
          <Label htmlFor="assistant-name">App name</Label>
          <Input
            id="assistant-name"
            value={name}
            onChange={(event) => setName(event.target.value)}
            maxLength={255}
            required
            disabled={create.isPending || create.isError}
          />
        </div>
      )}
      {/* Fixed once the connection exists: a retry only makes its key. */}
      <fieldset disabled={create.isPending || create.isError}>
        <AssistantPermissionFields role={role} setRole={setRole} />
      </fieldset>
      {create.isError && <MutationAlert error={create.error} fallback="Couldn’t create a key. Try again." />}
      <Button type="submit" loading={create.isPending} disabled={!name.trim()}>
        {create.isError ? "Try again" : "Create key"}
      </Button>
    </form>
  );
}

function Instructions({ app, mcpUrl, signIn }: { app: AssistantAppId; mcpUrl: string; signIn: boolean }) {
  const appName = ASSISTANT_APPS.find(({ id }) => id === app)!.name;
  const [useKey, setUseKey] = useState(false);
  const guide = (
    <a href={DOCS_ASSISTANT_URL} target="_blank" rel="noopener noreferrer" className={textLinkClass}>
      setup guide
    </a>
  );

  if (app === "claude" || app === "chatgpt") {
    if (!mcpUrl.startsWith("https://")) {
      return (
        <p className="max-w-prose text-sm">
          {appName} connects over the internet, so Shortlist needs an https:// address that opens away from home. Change
          the address above once you have one. The {guide} has the steps.
        </p>
      );
    }
    return (
      <div className="space-y-3">
        <Paste
          step={{
            where:
              app === "claude"
                ? "In Claude, open Settings, then Connectors, add a custom connector and paste this address."
                : "In ChatGPT, open Plugins, press +, choose Add custom MCP server and paste this address. Choose OAuth.",
            text: mcpUrl,
          }}
          label="Copy address"
        />
        <p className="max-w-prose text-sm text-muted-foreground">
          The address has to open away from home. Your {appName} plan decides whether you can add it. See the {guide}.
        </p>
      </div>
    );
  }
  if (!signIn || useKey) return <WithKey app={app} appName={appName} mcpUrl={mcpUrl} />;

  const step = signInCommand(app, mcpUrl) ?? {
    where: "Give the app this address. If it asks how to sign in, choose OAuth.",
    text: mcpUrl,
  };
  return (
    <div className="space-y-3">
      <Paste step={step} label={app === "other" ? "Copy address" : "Copy"} />
      <p className="max-w-prose text-sm text-muted-foreground">
        Shortlist then opens in your browser, where you choose what the app may do.{" "}
        <button type="button" className={textLinkClass} onClick={() => setUseKey(true)}>
          Use a key instead
        </button>
      </p>
    </div>
  );
}

/** Pick an app and get the text that connects it. */
export function ConnectApp({ mcpUrl, signIn, onClose }: { mcpUrl: string; signIn: boolean; onClose?: () => void }) {
  const [app, setApp] = useState<AssistantAppId>("claude-code");
  return (
    <section aria-labelledby="connect-app" className="space-y-4 rounded-lg border bg-card p-5 sm:p-6">
      <div className="flex items-center justify-between gap-3">
        <h2 id="connect-app" className="font-semibold">
          Connect an app
        </h2>
        {onClose && (
          <Button variant="ghost" size="sm" onClick={onClose}>
            Close
          </Button>
        )}
      </div>
      <Segmented
        ariaLabel="App"
        value={app}
        onChange={setApp}
        options={ASSISTANT_APPS.map(({ id, name }) => ({ value: id, label: name }))}
      />
      {/* All of them stay mounted: a key made for one app must still be there after a look at another. */}
      {ASSISTANT_APPS.map(({ id }) => (
        <div key={id} hidden={id !== app}>
          <Instructions app={id} mcpUrl={mcpUrl} signIn={signIn} />
        </div>
      ))}
    </section>
  );
}
