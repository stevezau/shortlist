import { useEffect, useId, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router";

import { MutationAlert } from "@/components/mutation-alert";
import { CopyButton } from "@/components/copy-button";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { SettingsPanel } from "@/components/settings/section-layout";
import { useReportUnsaved } from "@/components/settings/unsaved";
import { Skeleton } from "@/components/ui/skeleton";
import { useDisconnectSso, useSaveAndConnectSso, useSession, useSsoSettings } from "@/lib/queries";
import { DOCS_SINGLE_SIGN_ON_URL } from "@/lib/support";
import type { SsoSettings, SsoSettingsInput } from "@/lib/types";

/** `?sso=` from the provider's redirect back, read once and then dropped so a refresh doesn't repeat it. */
function useConnectOutcome(): string | null {
  const [searchParams] = useSearchParams();
  const { pathname, hash } = useLocation();
  const navigate = useNavigate();
  const [outcome] = useState(() => searchParams.get("sso"));

  useEffect(() => {
    if (!searchParams.has("sso")) return;
    const rest = new URLSearchParams(searchParams);
    rest.delete("sso");
    void navigate({ pathname, search: rest.toString(), hash }, { replace: true });
  }, [searchParams, pathname, hash, navigate]);

  return outcome;
}

function Field({
  label,
  hint,
  ...input
}: { label: string; hint?: string } & React.InputHTMLAttributes<HTMLInputElement>) {
  const id = useId();
  return (
    <div className="space-y-1.5">
      <Label htmlFor={id}>{label}</Label>
      <Input id={id} aria-describedby={hint ? `${id}-hint` : undefined} {...input} />
      {hint && (
        <p id={`${id}-hint`} className="text-xs text-muted-foreground">
          {hint}
        </p>
      )}
    </div>
  );
}

function SsoForm({ settings, readOnly }: { settings: SsoSettings; readOnly: boolean }) {
  const [draft, setDraft] = useState<SsoSettingsInput>({
    name: settings.name,
    issuer: settings.issuer,
    client_id: settings.client_id,
    client_secret: "",
  });
  const save = useSaveAndConnectSso();
  const disconnect = useDisconnectSso();
  const callbackId = useId();
  const edited =
    draft.client_secret !== "" ||
    draft.name !== settings.name ||
    draft.issuer !== settings.issuer ||
    draft.client_id !== settings.client_id;
  // Saving sends the browser to the provider, which must not be asked about.
  useReportUnsaved(edited && !save.isPending && !save.isSuccess);

  const bind = (key: keyof SsoSettingsInput) => ({
    value: draft[key],
    onChange: (event: React.ChangeEvent<HTMLInputElement>) => setDraft({ ...draft, [key]: event.target.value }),
    readOnly,
    autoComplete: "off",
    spellCheck: false,
  });

  return (
    <div className="space-y-4">
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault();
          save.mutate(draft);
        }}
      >
        <Field label="Button name" placeholder="SSO" {...bind("name")} />
        <Field label="Provider address" inputMode="url" {...bind("issuer")} />
        <Field label="Client ID" {...bind("client_id")} />
        <Field
          label="Client secret"
          type="password"
          placeholder={settings.has_secret ? "•••••" : undefined}
          hint={settings.has_secret && !readOnly ? "A secret is saved. Leave this blank to keep it." : undefined}
          {...bind("client_secret")}
          // "off" is ignored on password boxes: this stops the browser filling in a saved password.
          autoComplete="new-password"
        />
        <div className="space-y-1.5">
          <Label htmlFor={callbackId}>Callback address</Label>
          <div className="flex flex-wrap items-center gap-2">
            <Input
              id={callbackId}
              value={settings.callback_url}
              readOnly
              className="min-w-0 flex-1 basis-48 font-mono text-xs"
            />
            <CopyButton text={settings.callback_url} />
          </div>
        </div>
        {readOnly ? (
          <p className="text-sm text-muted-foreground">Sign in with Plex to change these.</p>
        ) : (
          <Button type="submit" className="h-auto min-h-9 whitespace-normal" loading={save.isPending}>
            Save and connect my account
          </Button>
        )}
      </form>

      {/* Outside the form: a button inside it would also submit it. */}
      {save.isError && (
        <MutationAlert
          error={save.error}
          fallback="Couldn't save single sign-on. Try again."
          onRetry={() => save.mutate(draft)}
        />
      )}

      {settings.connected_as !== null && (
        <div className="flex flex-wrap items-center gap-3 border-t pt-4">
          <p className="min-w-0 break-words text-sm">Connected as {settings.connected_as}</p>
          <Button variant="outline" size="sm" loading={disconnect.isPending} onClick={() => disconnect.mutate()}>
            Disconnect
          </Button>
        </div>
      )}
      {disconnect.isError && (
        <MutationAlert error={disconnect.error} fallback="Couldn't disconnect. Try again." onRetry={() => disconnect.mutate()} />
      )}
    </div>
  );
}

/** Connect an OpenID Connect provider as a second way for the owner to sign in. */
export function SingleSignOnCard() {
  const settings = useSsoSettings();
  const session = useSession();
  const outcome = useConnectOutcome();
  // Closed until asked for when nothing is set up: most owners never use single sign-on.
  const [opened, setOpened] = useState(false);
  const data = settings.data;
  const closed =
    !opened && data !== undefined && !data.issuer && !data.client_id && !data.has_secret && data.connected_as === null;

  return (
    <section id="single-sign-on" aria-labelledby="single-sign-on-heading" className="scroll-mt-32 space-y-3 md:scroll-mt-8">
      <h2 id="single-sign-on-heading" className="text-lg font-semibold tracking-tight">
        Single sign-on
      </h2>
      <SettingsPanel>
        <div className="space-y-4 px-4 py-4 sm:px-5">
          <p className="text-sm text-muted-foreground">
            Sign in with Authentik, Authelia or any other OpenID Connect (OIDC) provider.{" "}
            <a
              href={DOCS_SINGLE_SIGN_ON_URL}
              target="_blank"
              rel="noopener noreferrer"
              className="font-medium text-foreground underline underline-offset-4"
            >
              Setup guide
            </a>
          </p>
          {outcome === "connected" && settings.data?.connected_as && (
            <p role="status" className="text-sm font-medium text-success">
              Your account is connected.
            </p>
          )}
          {outcome === "failed" && (
            <p role="alert" className="text-sm text-destructive-text">
              Couldn&apos;t connect your account. Check the details and try again.
            </p>
          )}
          {closed ? (
            <Button variant="outline" size="sm" onClick={() => setOpened(true)}>
              Set up
            </Button>
          ) : settings.data && !session.isPending ? (
            <SsoForm settings={settings.data} readOnly={session.data?.via === "oidc"} />
          ) : settings.isError ? (
            <div className="space-y-2">
              <MutationAlert error={settings.error} fallback="Couldn't load the single sign-on settings." />
              <Button variant="outline" size="sm" onClick={() => void settings.refetch()}>
                Try again
              </Button>
            </div>
          ) : (
            <Skeleton className="h-64 w-full" />
          )}
        </div>
      </SettingsPanel>
    </section>
  );
}
