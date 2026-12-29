import { useMutation } from "@tanstack/react-query";
import { ExternalLink, MessageCircle } from "lucide-react";
import { useId, useState, type ClipboardEvent, type FormEvent } from "react";

import { useFocusOnReturn } from "@/components/ai/use-focus-on-return";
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
import { AI_CHOICES } from "@/lib/providers";
import { useChatGpt, useChatGptChanged, useChatGptModels } from "@/lib/queries";
import type { ChatGptStatus } from "@/lib/types";

const USAGE_URL = "https://chatgpt.com/settings/usage";
const LINK = "inline-flex items-center gap-1 text-sm underline underline-offset-2 hover:text-foreground";

/**
 * The owner's own ChatGPT plan, a second AI connection beside the provider. A row of its own in Settings;
 * `bare` inside setup's card, which already names it.
 */
export function ChatGptCard({ bare }: { bare?: { selected: boolean; onBegin: () => void } }) {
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

  const disclosure = (
    <p>OpenAI gets titles, plots and your requests, plus people’s names and what they watched when you ask about them.</p>
  );
  const body = (
    <>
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
          ) : bare ? (
            bare.selected && <div className="max-w-prose text-sm text-muted-foreground">{disclosure}</div>
          ) : (
            <div className="max-w-prose space-y-1 text-sm text-muted-foreground">
              <p>
                Use the ChatGPT plan you already pay for, with no API key. It covers Ask Shortlist and AI rows that are
                the same for everyone. A list for each person needs one of the others.
              </p>
              {disclosure}
            </div>
          )}
          {unconfirmed && (
            <p role="alert" className="max-w-prose text-sm text-warning">
              ChatGPT didn’t confirm the sign-out. Disconnect Shortlist in your ChatGPT settings.
            </p>
          )}
          <SignIn
            onBegin={bare?.onBegin}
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
    </>
  );

  if (bare) return <div className="space-y-3">{body}</div>;
  return (
    <section
      id="connection-chatgpt"
      aria-labelledby="connection-chatgpt-title"
      className="scroll-mt-32 space-y-3 px-4 py-3.5 sm:px-5 md:scroll-mt-8"
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border bg-elevated">
          <MessageCircle aria-hidden className="h-4 w-4 text-primary" />
        </span>
        <h3 id="connection-chatgpt-title" className="text-sm font-semibold">
          {AI_CHOICES.chatgpt.title}
        </h3>
        {status.data && (
          <Badge variant={status.data.status === "connected" ? "success" : "secondary"}>
            {status.data.status === "connected" ? "Connected" : "Not connected"}
          </Badge>
        )}
      </div>
      {status.data?.status === "connected" && (
        <p className="max-w-prose text-sm text-muted-foreground sm:pl-11">{AI_CHOICES.chatgpt.settings}</p>
      )}
      <div className="space-y-3 sm:pl-11">{body}</div>
    </section>
  );
}

/**
 * Open ChatGPT, then take back the address it lands on: that page is on the browser's own computer, where nothing
 * answers. It looks like a fault, so the steps show before ChatGPT opens.
 */
function SignIn({ onBegin, onSignedIn }: { onBegin?: () => void; onSignedIn: (firstTime: boolean) => void }) {
  const addressId = useId();
  const changed = useChatGptChanged();
  const [address, setAddress] = useState("");
  const { field, leave, forget } = useFocusOnReturn();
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

  // The server names the address ChatGPT sends the owner to inside the link it made.
  const callback = new URLSearchParams(start.data?.url.split("?")[1]).get("redirect_uri");

  const begin = () => {
    finish.reset();
    setAddress("");
    forget();
    onBegin?.();
    start.mutate();
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (address.trim()) finish.mutate(address.trim());
  };

  const paste = (event: ClipboardEvent) => {
    const pasted = event.clipboardData.getData("text").trim();
    forget();
    if (!callback || !pasted.startsWith(`${callback}?`) || finish.isPending) return;
    event.preventDefault();
    setAddress(pasted);
    finish.mutate(pasted);
  };

  return (
    <div className="space-y-3">
      {!start.data && (
        <Button type="button" variant="outline" loading={start.isPending} onClick={begin}>
          Continue with ChatGPT
        </Button>
      )}
      {start.isError && <MutationAlert error={start.error} fallback="Couldn’t start the sign-in. Try again." />}
      {start.data && (
        <form onSubmit={submit} className="space-y-3">
          <ol className="max-w-prose list-decimal space-y-3 pl-5 text-sm">
            <li className="space-y-2">
              <p>Sign in to ChatGPT and allow Shortlist.</p>
              <Button asChild variant="outline" size="sm">
                <a
                  href={start.data.url}
                  target="_blank"
                  rel="noreferrer"
                  onClick={leave}
                >
                  Open ChatGPT
                  <ExternalLink aria-hidden="true" />
                </a>
              </Button>
            </li>
            <li>
              <p>
                You land on a page that can’t load. That is expected, and you’re nearly done. Copy its whole address,
                which starts with <span className="[overflow-wrap:anywhere]">http://127.0.0.1</span>.
              </p>
            </li>
            <li className="space-y-2">
              <Label htmlFor={addressId} className="block font-normal">
                Paste the address here within 10 minutes.
              </Label>
              <div className="flex flex-wrap gap-2">
                <Input
                  ref={field}
                  id={addressId}
                  value={address}
                  placeholder={callback ? `${callback}?code=…` : undefined}
                  autoComplete="off"
                  spellCheck={false}
                  className="min-w-0 flex-1 basis-56"
                  onPaste={paste}
                  onChange={(event) => setAddress(event.target.value)}
                />
                <Button type="submit" loading={finish.isPending} disabled={!address.trim()}>
                  Finish sign-in
                </Button>
              </div>
            </li>
          </ol>
          <Button type="button" variant="ghost" size="sm" onClick={begin}>
            Start again
          </Button>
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
