import { useMutation } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useId, useState, type FormEvent } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { TestResult } from "@/components/test-result";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { useChatGpt, useChatGptChanged, useChatGptModels } from "@/lib/queries";
import type { ChatGptStatus } from "@/lib/types";

const USAGE_URL = "https://chatgpt.com/settings/usage";
/** OpenAI sends people nowhere else. It is their own computer, where nothing answers, so it looks like a fault. */
const WHAT_HAPPENS =
  "After you sign in, your browser shows a page that can’t load, at an address starting with http://127.0.0.1. That is expected. Copy the whole address and paste it here.";
const LINK = "inline-flex items-center gap-1 text-sm underline underline-offset-2 hover:text-foreground";

/** The owner's own ChatGPT plan, a second AI connection beside the provider. */
export function ChatGptCard() {
  const status = useChatGpt();
  const changed = useChatGptChanged();
  // Said once, after the first sign-in or a sign-out ChatGPT didn't confirm.
  const [welcome, setWelcome] = useState(false);
  const [unconfirmed, setUnconfirmed] = useState(false);
  const forget = useMutation({
    mutationFn: api.forgetChatGpt,
    onSuccess: ({ revoked }) => {
      setUnconfirmed(!revoked);
      changed();
    },
  });

  return (
    <section
      id="connection-chatgpt"
      aria-labelledby="connection-chatgpt-title"
      className="scroll-mt-32 space-y-3 px-4 py-3.5 sm:px-5 md:scroll-mt-8"
    >
      <div className="flex flex-wrap items-center gap-2">
        <h3 id="connection-chatgpt-title" className="text-sm font-semibold">
          ChatGPT plan
        </h3>
        {status.data?.status === "connected" && <Badge variant="secondary">Using ChatGPT plan</Badge>}
      </div>
      {status.isPending ? (
        <Skeleton className="h-9 w-48" role="status" aria-label="Loading the ChatGPT plan" />
      ) : status.isError ? (
        <ErrorState compact error={status.error} onRetry={() => void status.refetch()} />
      ) : status.data.status === "connected" ? (
        <Connected
          status={status.data}
          welcome={welcome}
          onDismiss={() => setWelcome(false)}
          onSignedOut={(revoked) => {
            setWelcome(false);
            setUnconfirmed(!revoked);
          }}
        />
      ) : (
        <>
          {status.data.status === "sign_in_again" ? (
            <p role="alert" className="max-w-prose text-sm text-warning">
              ChatGPT signed you out. Sign in again.
            </p>
          ) : (
            <div className="max-w-prose space-y-1 text-sm text-muted-foreground">
              <p>
                Use the ChatGPT plan you already pay for, with no API key. It covers Ask Shortlist and AI rows that are
                the same for everyone; a list for each person still needs an API key.
              </p>
              <p>
                OpenAI gets titles, plots and your requests, plus people’s names and what they watched when you ask about
                them.
              </p>
            </div>
          )}
          {unconfirmed && (
            <p role="alert" className="max-w-prose text-sm text-warning">
              ChatGPT didn’t confirm the sign-out. Disconnect Shortlist in your ChatGPT settings.
            </p>
          )}
          <SignIn
            onSignedIn={(firstTime) => {
              setUnconfirmed(false);
              setWelcome(firstTime);
            }}
          />
        </>
      )}
      {status.data && (status.data.status === "connected" || status.data.email) && (
        <Button type="button" variant="ghost" size="sm" loading={forget.isPending} onClick={() => forget.mutate()}>
          Forget this account
        </Button>
      )}
      {forget.isError && <MutationAlert error={forget.error} fallback="Couldn’t forget the account. Try again." />}
    </section>
  );
}

/** Open ChatGPT, then take back the address it lands on: that page is on the browser's own computer. */
function SignIn({ onSignedIn }: { onSignedIn: (firstTime: boolean) => void }) {
  const addressId = useId();
  const changed = useChatGptChanged();
  const [address, setAddress] = useState("");
  const start = useMutation({ mutationFn: api.startChatGptSignIn });
  const finish = useMutation({
    mutationFn: api.finishChatGptSignIn,
    onSuccess: (result) => {
      setAddress("");
      start.reset();
      onSignedIn(result.first_time);
      changed();
    },
  });

  const open = () => {
    finish.reset();
    // Opened before the request, or the browser blocks it as a pop-up.
    const tab = window.open("", "_blank");
    if (tab) tab.opener = null;
    start.mutate(undefined, {
      onSuccess: ({ url }) => tab?.location.replace(url),
      onError: () => tab?.close(),
    });
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (address.trim()) finish.mutate(address.trim());
  };

  return (
    <div className="space-y-3">
      {!start.data && (
        <>
          <p className="max-w-prose text-sm">{WHAT_HAPPENS}</p>
          <Button type="button" variant="outline" loading={start.isPending} onClick={open}>
            Continue with ChatGPT
          </Button>
        </>
      )}
      {start.isError && <MutationAlert error={start.error} fallback="Couldn’t start the sign-in. Try again." />}
      {start.data && (
        <form onSubmit={submit} className="space-y-2">
          <Label htmlFor={addressId} className="block max-w-prose font-normal">
            {WHAT_HAPPENS}
          </Label>
          <div className="flex flex-wrap gap-2">
            <Input
              id={addressId}
              value={address}
              placeholder="http://127.0.0.1:47899/auth/callback?code=…"
              autoComplete="off"
              spellCheck={false}
              className="min-w-0 flex-1 basis-64"
              onChange={(event) => setAddress(event.target.value)}
            />
            <Button type="submit" loading={finish.isPending} disabled={!address.trim()}>
              Finish sign-in
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
            <a href={start.data.url} target="_blank" rel="noreferrer" className={LINK}>
              Open the sign-in page
              <ExternalLink aria-hidden="true" className="size-3.5" />
            </a>
            <Button type="button" variant="ghost" size="sm" onClick={open}>
              Start again
            </Button>
          </div>
        </form>
      )}
      {finish.isError && <MutationAlert error={finish.error} fallback="Couldn’t finish the sign-in. Try again." />}
    </div>
  );
}

function Connected({
  status,
  welcome,
  onDismiss,
  onSignedOut,
}: {
  status: ChatGptStatus;
  welcome: boolean;
  onDismiss: () => void;
  onSignedOut: (revoked: boolean) => void;
}) {
  const modelId = useId();
  const changed = useChatGptChanged();
  const models = useChatGptModels(true);
  const save = useMutation({ mutationFn: api.saveChatGpt, onSettled: changed });
  const test = useMutation({ mutationFn: api.testChatGpt });
  const signOut = useMutation({
    mutationFn: api.signOutChatGpt,
    onSuccess: ({ revoked }) => {
      onSignedOut(revoked);
      changed();
    },
  });
  const listed = models.data ?? [];
  // A saved model the list no longer has still shows, so the box never names another one.
  const gone = status.model && models.data && !listed.some((model) => model.slug === status.model);

  return (
    <div className="space-y-3">
      {welcome && (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-elevated p-3">
          <p className="text-sm">You’re using your ChatGPT plan</p>
          <Button type="button" size="sm" onClick={onDismiss}>
            Got it
          </Button>
        </div>
      )}
      {status.email && <p className="text-sm text-muted-foreground [overflow-wrap:anywhere]">{status.email}</p>}
      <div className="flex flex-wrap items-end gap-2">
        <div className="min-w-0 flex-1 basis-56 space-y-1">
          <Label htmlFor={modelId}>Model</Label>
          <Select
            id={modelId}
            value={status.model || listed[0]?.slug || ""}
            disabled={!models.data || save.isPending}
            onChange={(event) => save.mutate({ model: event.target.value })}
          >
            {gone && <option value={status.model}>{status.model}</option>}
            {listed.map((model) => (
              <option key={model.slug} value={model.slug}>
                {model.display_name}
              </option>
            ))}
          </Select>
        </div>
        <Button type="button" variant="outline" loading={test.isPending} onClick={() => test.mutate()}>
          Test
        </Button>
      </div>
      {models.isError && <MutationAlert error={models.error} fallback="Couldn’t list models. Try again." />}
      <TestResult result={test.data} error={test.error} />
      <label className="flex cursor-pointer items-center gap-2 text-sm">
        <input
          type="checkbox"
          className="size-4 shrink-0 accent-primary"
          checked={status.background}
          disabled={save.isPending}
          onChange={(event) => save.mutate({ background: event.target.checked })}
        />
        Let scheduled rows for everyone use your ChatGPT plan
      </label>
      {save.isError && <MutationAlert error={save.error} fallback="Couldn’t save that. Try again." />}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <a href={USAGE_URL} target="_blank" rel="noreferrer" className={LINK}>
          Manage usage
          <ExternalLink aria-hidden="true" className="size-3.5" />
        </a>
        <Button type="button" variant="outline" size="sm" loading={signOut.isPending} onClick={() => signOut.mutate()}>
          Sign out
        </Button>
      </div>
      {signOut.isError && <MutationAlert error={signOut.error} fallback="Couldn’t sign out. Try again." />}
    </div>
  );
}
