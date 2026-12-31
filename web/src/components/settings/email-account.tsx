import { useEffect, useState } from "react";

import { CopyButton } from "@/components/copy-button";
import { Segmented } from "@/components/fields/segmented";
import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { SecretInput } from "@/components/ui/secret-input";
import { Skeleton } from "@/components/ui/skeleton";
import { Switch } from "@/components/ui/switch";
import { api } from "@/lib/api";
import { REDACTED } from "@/lib/constants";
import {
  useConnectEmail,
  useDisconnectEmail,
  useEmailChanged,
  useMicrosoftCheck,
  useSendEmailTest,
  useStartMicrosoftSignIn,
  type useEmailStatus,
} from "@/lib/queries";
import { selectedClass, unselectedClass } from "@/lib/selected";
import type { EmailConnect, EmailProvider, EmailStatus, MicrosoftCode, Settings } from "@/lib/types";
import { cn } from "@/lib/utils";

/** What each provider's own page calls the thing to press, where it is not obvious. */
const PASSWORD_HINTS: Record<string, string> = {
  gmail: "Needs 2-Step Verification on your Google account. Type any name there, press Create and copy the 16 letters.",
  icloud: "Sign in, then choose App-Specific Passwords.",
  yahoo: "Choose Create app password.",
  aol: "Choose Create app password.",
};

type Security = "starttls" | "tls" | "none";

export function Field({ id, label, children }: { id: string; label: string; children: React.ReactNode }) {
  return (
    <div className="space-y-2">
      <Label htmlFor={id}>{label}</Label>
      {children}
    </div>
  );
}

/** A switch beside its name, with a line under the name where one helps. */
export function SwitchRow({
  id,
  label,
  hint,
  checked,
  onChange,
}: {
  id: string;
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (on: boolean) => void;
}) {
  return (
    <div className="flex items-start justify-between gap-4">
      <div className="min-w-0 space-y-0.5">
        <Label htmlFor={id}>{label}</Label>
        {hint && (
          <p id={`${id}-hint`} className="text-sm text-muted-foreground">
            {hint}
          </p>
        )}
      </div>
      <Switch id={id} checked={checked} aria-describedby={hint ? `${id}-hint` : undefined} onCheckedChange={onChange} />
    </div>
  );
}

/** A saved password shows as dots and is sent blank, which the server reads as "keep it". */
function usePassword(saved: boolean) {
  const [typed, setTyped] = useState<string | null>(null);
  // The dots stand for the saved password, so they go when it no longer applies.
  const value = typed === null || typed === REDACTED ? (saved ? REDACTED : "") : typed;
  const password = value === REDACTED ? "" : value;
  return { value, setTyped, password, ready: saved || password !== "" };
}

function AddressField({
  value,
  onChange,
  onBlur,
}: {
  value: string;
  onChange: (value: string) => void;
  onBlur?: () => void;
}) {
  return (
    <Field id="email-address" label="Address">
      <Input
        id="email-address"
        type="email"
        autoComplete="off"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        onBlur={onBlur}
      />
    </Field>
  );
}

function PasswordInput({
  password,
  saved,
  placeholder,
}: {
  password: ReturnType<typeof usePassword>;
  saved: boolean;
  placeholder?: string;
}) {
  return (
    <SecretInput
      id="email-password"
      aria-label="Password"
      autoComplete="new-password"
      placeholder={placeholder}
      value={password.value}
      saved={saved}
      onChange={password.setTyped}
    />
  );
}

function ConnectButton({ pending, disabled }: { pending: boolean; disabled: boolean }) {
  return (
    <Button type="submit" disabled={disabled || pending}>
      {pending ? "Connecting" : "Connect"}
    </Button>
  );
}

interface PanelProps {
  status: EmailStatus;
  pending: boolean;
  onConnect: (body: EmailConnect) => void;
}

function AppPasswordPanel({
  provider,
  status,
  pending,
  onConnect,
  typedAddress,
}: PanelProps & { provider: EmailProvider; typedAddress: string }) {
  const current = status.provider === provider.id ? (status.connected_as ?? "") : "";
  const [address, setAddress] = useState(typedAddress || current);
  const saved = current !== "" && address.trim() === current;
  const password = usePassword(saved);
  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        onConnect({ provider: provider.id, address: address.trim(), password: password.password });
      }}
    >
      <AddressField value={address} onChange={setAddress} />
      <ol className="space-y-4">
        <li className="space-y-2">
          <p className="text-sm font-medium">1. Make an app password</p>
          {provider.password_url && (
            <Button asChild variant="outline" size="sm">
              <a href={provider.password_url} target="_blank" rel="noreferrer">
                Open {provider.name}’s page
              </a>
            </Button>
          )}
          {PASSWORD_HINTS[provider.id] && (
            <p className="text-sm text-muted-foreground">{PASSWORD_HINTS[provider.id]}</p>
          )}
        </li>
        <li className="space-y-2">
          <p className="text-sm font-medium">2. Paste it here</p>
          <PasswordInput password={password} saved={saved} />
        </li>
      </ol>
      <ConnectButton pending={pending} disabled={!address.trim() || !password.ready} />
    </form>
  );
}

/** "address": nothing to show yet. "found": only the password. "fields": everything, typed by hand.
 *  "elsewhere": the address belongs to a provider this form cannot connect. */
type Stage = "address" | "found" | "fields" | "elsewhere";

function ManualPanel({
  settings,
  status,
  pending,
  onConnect,
  onUseProvider,
}: PanelProps & { settings: Settings; onUseProvider: (id: string, address: string) => void }) {
  const text = (key: string, fallback = "") => String(settings[key] ?? fallback);
  const current = status.provider === "other" ? (status.connected_as ?? "") : "";
  const [address, setAddress] = useState(current);
  const [stage, setStage] = useState<Stage>(current ? "fields" : "address");
  const [looked, setLooked] = useState(current);
  const [looking, setLooking] = useState(false);
  const [server, setServer] = useState(current ? text("email.server") : "");
  const [port, setPort] = useState(current ? text("email.port", "587") : "587");
  const [security, setSecurity] = useState<Security>(
    (current ? text("email.security", "starttls") : "starttls") as Security,
  );
  const [username, setUsername] = useState(current ? text("email.username") : "");
  const [elsewhere, setElsewhere] = useState("");
  // The server only reuses a saved password for the same account on the same server (`_kept_password`).
  const hadPassword = current !== "" && address.trim() === current && settings["email.password"] === REDACTED;
  const saved =
    hadPassword &&
    server.trim().toLowerCase() === text("email.server").toLowerCase() &&
    port === text("email.port", "587") &&
    security === text("email.security", "starttls");
  const password = usePassword(saved);
  const passwordAgain = hadPassword && !saved;
  const owner = status.providers.find((entry) => entry.id === elsewhere);
  const domain = looked.split("@")[1] ?? "";

  const lookUp = async () => {
    const value = address.trim();
    if (value === looked || !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(value)) return;
    setLooked(value);
    setLooking(true);
    // A failed lookup is the same as nothing found: the owner types the settings in.
    const found = await api.lookupEmail(value).catch(() => null);
    setLooking(false);
    if (found?.provider) {
      setElsewhere(found.provider);
      setServer("");
      setUsername("");
      setStage("elsewhere");
      return;
    }
    if (found) {
      setServer(found.server);
      setPort(String(found.port));
      setSecurity(found.security as Security);
      setUsername(found.username);
      setStage("found");
      return;
    }
    if (stage === "found" || stage === "elsewhere") {
      setServer("");
      setPort("587");
      setSecurity("starttls");
      setUsername("");
    }
    setStage("fields");
  };

  return (
    <form
      className="space-y-4"
      onSubmit={(event) => {
        event.preventDefault();
        // Enter in the address box submits before it blurs.
        if (stage === "address" || stage === "elsewhere") {
          void lookUp();
          return;
        }
        onConnect({
          provider: "other",
          address: address.trim(),
          password: password.password,
          server: server.trim(),
          port: Number(port),
          security,
          username,
        });
      }}
    >
      <AddressField value={address} onChange={setAddress} onBlur={() => void lookUp()} />
      {stage === "address" && !looking && (
        <Button type="submit" disabled={!address.trim()}>
          Continue
        </Button>
      )}
      {looking && <Skeleton className="h-9 w-full" />}
      {stage === "found" && !looking && (
        <p className="text-sm text-muted-foreground">
          Found the settings for {domain}{" "}
          <Button type="button" variant="link" className="h-auto p-0" onClick={() => setStage("fields")}>
            Change them
          </Button>
        </p>
      )}
      {stage === "elsewhere" && !looking && elsewhere === "outlook" && (
        <p role="status" className="text-sm">
          Outlook and Hotmail no longer accept a password here. Use another account, such as Gmail.
        </p>
      )}
      {stage === "elsewhere" && !looking && elsewhere !== "outlook" && owner && (
        <div className="flex flex-wrap items-center gap-3">
          <p role="status" className="text-sm">
            This is {/^[aeiou]/i.test(owner.name) ? "an" : "a"} {owner.name} address.
          </p>
          <Button type="button" variant="outline" size="sm" onClick={() => onUseProvider(owner.id, address.trim())}>
            Use {owner.name}
          </Button>
        </div>
      )}
      {stage === "fields" && (
        <>
          <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_7rem]">
            <Field id="email-server" label="Mail server">
              <Input
                id="email-server"
                value={server}
                placeholder="smtp.example.com"
                onChange={(event) => setServer(event.target.value)}
              />
            </Field>
            <Field id="email-port" label="Port">
              <Input
                id="email-port"
                inputMode="numeric"
                value={port}
                onChange={(event) => setPort(event.target.value.replace(/\D/g, ""))}
              />
            </Field>
          </div>
          <div className="space-y-2">
            <Segmented<Security>
              legend="Encryption"
              value={security}
              options={[
                { value: "starttls", label: "STARTTLS" },
                { value: "tls", label: "TLS" },
                { value: "none", label: "None" },
              ]}
              onChange={setSecurity}
            />
            {security === "none" && (
              <p className="text-sm text-warning">
                The password and every address travel unencrypted. Only use this for a mail server on your own network.
              </p>
            )}
          </div>
          <Field id="email-username" label="User name">
            <Input
              id="email-username"
              autoComplete="off"
              value={username}
              onChange={(event) => setUsername(event.target.value)}
            />
          </Field>
        </>
      )}
      {(stage === "found" || stage === "fields") && (
        <>
          <Field id="email-password" label="Password">
            <PasswordInput
              password={password}
              saved={saved}
              placeholder={passwordAgain ? "Enter the password again" : undefined}
            />
          </Field>
          <ConnectButton
            pending={pending}
            disabled={looking || !address.trim() || !server.trim() || (passwordAgain && !password.password)}
          />
        </>
      )}
    </form>
  );
}

/** One sign-in code on screen, checked until it is used, refused, out of date or cancelled. */
function SignInCode({
  code,
  onConnected,
  onClose,
}: {
  code: MicrosoftCode;
  onConnected: (message: string) => void;
  onClose: () => void;
}) {
  const [expired, setExpired] = useState(false);
  const check = useMicrosoftCheck(code.user_code, !expired);
  const result = check.data;

  useEffect(() => {
    const timer = setTimeout(() => setExpired(true), code.expires_in * 1000);
    return () => clearTimeout(timer);
  }, [code]);
  useEffect(() => {
    if (result?.status === "connected") onConnected(result.message);
  }, [result, onConnected]);

  const over = expired || result?.status === "failed";
  return (
    <div className="space-y-3">
      {over ? (
        <p role="status" className="text-sm text-destructive-text">
          {result?.status === "failed" ? result.message : "That code ran out. Sign in again."}
        </p>
      ) : (
        <>
          <p className="text-sm">
            Open{" "}
            <a
              href={code.verification_uri}
              target="_blank"
              rel="noreferrer"
              className="text-primary underline underline-offset-4"
            >
              microsoft.com/link
            </a>{" "}
            and enter this code
          </p>
          <div className="flex flex-wrap items-center gap-3">
            <span className="break-all font-mono text-3xl font-semibold tracking-widest">{code.user_code}</span>
            <CopyButton text={code.user_code} />
          </div>
          <p role="status" className="text-sm text-muted-foreground">
            Waiting for you to sign in…
          </p>
        </>
      )}
      <Button type="button" variant="outline" size="sm" onClick={onClose}>
        {over ? "Start again" : "Cancel"}
      </Button>
    </div>
  );
}

function MicrosoftPanel({ onConnected }: { onConnected: (message: string) => void }) {
  const start = useStartMicrosoftSignIn();
  if (start.data) return <SignInCode code={start.data} onConnected={onConnected} onClose={start.reset} />;
  return (
    <div className="space-y-3">
      <Button type="button" loading={start.isPending} onClick={() => start.mutate()}>
        Sign in with Microsoft
      </Button>
      {start.isError && <MutationAlert error={start.error} fallback="Couldn’t start the sign-in." />}
    </div>
  );
}

function ProviderTiles({
  providers,
  value,
  onChange,
}: {
  providers: EmailProvider[];
  value: string;
  onChange: (id: string) => void;
}) {
  return (
    <div role="radiogroup" aria-label="Send from" className="grid grid-cols-2 gap-2 sm:grid-cols-3">
      {providers.map((provider) => (
        <label key={provider.id} className="cursor-pointer">
          <input
            type="radio"
            name="email-provider"
            className="peer sr-only"
            checked={value === provider.id}
            onChange={() => onChange(provider.id)}
          />
          <span
            className={cn(
              "flex min-h-11 items-center justify-center rounded-md border px-2 py-2 text-center text-sm font-medium transition-colors peer-focus-visible:ring-2 peer-focus-visible:ring-ring",
              value === provider.id ? selectedClass : unselectedClass,
            )}
          >
            {provider.name}
          </span>
        </label>
      ))}
    </div>
  );
}

/** Settings, Requests, Email, "Send from": the connected account, or the way to connect one. */
export function EmailAccount({
  settings,
  status,
  dirty,
  onDisconnected,
}: {
  settings: Settings;
  status: ReturnType<typeof useEmailStatus>;
  /** Unsaved changes in the rest of the form, which a test would not use. */
  dirty: boolean;
  onDisconnected: () => void;
}) {
  const [changing, setChanging] = useState(false);
  const [chosen, setChosen] = useState("");
  const [confirming, setConfirming] = useState(false);
  const [signedIn, setSignedIn] = useState("");
  // An address typed under Other, carried to its provider's own form.
  const [carried, setCarried] = useState("");
  const connect = useConnectEmail();
  const disconnect = useDisconnectEmail();
  const test = useSendEmailTest();
  const changed = useEmailChanged();

  const data = status.data;
  if (!data) {
    return (
      <div className="p-4 sm:px-5">
        {status.isError && <ErrorState error={status.error} onRetry={() => void status.refetch()} />}
        {status.isLoading && <Skeleton className="h-9 w-full" />}
      </div>
    );
  }

  const connectedAs = data.connected_as;
  const picking = !connectedAs || changing;
  const provider = data.providers.find((entry) => entry.id === (chosen || (changing ? data.provider : "")));
  const providerName =
    data.provider === "other"
      ? String(settings["email.server"] ?? "")
      : (data.providers.find((entry) => entry.id === data.provider)?.name ?? data.provider);
  // The message of the last connect, kept after its form has closed.
  const answer = connect.data ?? (signedIn ? { ok: true, message: signedIn } : null);

  const clear = () => {
    setSignedIn("");
    connect.reset();
    test.reset();
  };
  const close = () => {
    setChanging(false);
    setChosen("");
    setCarried("");
  };
  const onConnect = (body: EmailConnect) => {
    clear();
    connect.mutate(body, {
      onSuccess: (result) => {
        if (result.ok) close();
      },
    });
  };
  const onSignedIn = (message: string) => {
    setSignedIn(message);
    close();
    changed();
  };

  return (
    <section aria-labelledby="email-account-heading" className="space-y-4 p-4 sm:px-5">
      {picking ? (
        <>
          <h3 id="email-account-heading" className="text-sm font-medium">
            Send from
          </h3>
          <p className="!mt-1 text-sm text-muted-foreground">Shortlist sends through your own email account.</p>
          <ProviderTiles
            providers={data.providers}
            value={provider?.id ?? ""}
            onChange={(id) => {
              clear();
              setCarried("");
              setChosen(id);
            }}
          />
          {provider?.how === "app_password" && (
            <AppPasswordPanel
              key={provider.id}
              provider={provider}
              status={data}
              pending={connect.isPending}
              onConnect={onConnect}
              typedAddress={carried}
            />
          )}
          {provider?.how === "sign_in" && <MicrosoftPanel onConnected={onSignedIn} />}
          {provider?.how === "manual" && (
            <ManualPanel
              settings={settings}
              status={data}
              pending={connect.isPending}
              onConnect={onConnect}
              onUseProvider={(id, address) => {
                clear();
                setCarried(address);
                setChosen(id);
              }}
            />
          )}
          {changing && (
            <div className="flex flex-wrap gap-2">
              <Button type="button" variant="outline" size="sm" onClick={close}>
                Cancel
              </Button>
              <Button type="button" variant="outline" size="sm" onClick={() => setConfirming(true)}>
                Disconnect
              </Button>
            </div>
          )}
        </>
      ) : (
        <>
          <p id="email-account-heading" className="break-words text-sm font-medium">
            Sending from {connectedAs} with {providerName}
          </p>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" onClick={() => test.mutate()} disabled={dirty || test.isPending}>
              {test.isPending ? "Sending…" : "Send a test to me"}
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                clear();
                setChanging(true);
              }}
            >
              Change
            </Button>
          </div>
          {dirty && <p className="text-sm text-muted-foreground">Press Save email first, then send.</p>}
        </>
      )}
      {answer && (
        <p role="status" className={answer.ok ? "text-sm text-success" : "text-sm text-destructive-text"}>
          {answer.message}
        </p>
      )}
      {connect.isError && <MutationAlert error={connect.error} fallback="Couldn’t connect. Nothing changed." />}
      {test.data && (
        <p role="status" className={test.data.ok ? "text-sm text-success" : "text-sm text-destructive-text"}>
          {test.data.message}
        </p>
      )}
      {test.isError && <MutationAlert error={test.error} fallback="Couldn’t send the test." />}
      {disconnect.isError && <MutationAlert error={disconnect.error} fallback="Couldn’t disconnect." />}

      <Dialog open={confirming} onOpenChange={setConfirming}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Disconnect this account?</DialogTitle>
            <DialogDescription>All emails are switched off. To send again, connect an account and switch them on.</DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirming(false)}>
              Keep it
            </Button>
            <Button
              variant="destructive"
              onClick={() => {
                setConfirming(false);
                clear();
                disconnect.mutate(undefined, {
                  onSuccess: () => {
                    close();
                    onDisconnected();
                  },
                });
              }}
            >
              Disconnect
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </section>
  );
}
