import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { PlugZap } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { ConnectionCard, type ConnectionField } from "@/components/connection-card";
import { MutationAlert } from "@/components/mutation-alert";
import { AiSearchSetting } from "@/components/settings/ai-search-setting";
import { TestResult } from "@/components/test-result";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { settingString } from "@/lib/format";
import { planWords, signInUnderWay } from "@/lib/plans";
import { AI_CHOICES, aiKind, aiName, type AiChoice } from "@/lib/providers";
import { AI_CHECK, usePlans, usePlansChanged, useResetSettings, useSignInDone } from "@/lib/queries";
import type { ConnectionTestResult, Plan, Settings } from "@/lib/types";
import { cn } from "@/lib/utils";

import { AiConnect } from "./ai-connect";
import { PlanPanel, SignOutUnconfirmed } from "./plan-panel";

/** Everything a connection saves. Remove resets all of it. */
const AI_KEYS = [
  "curator.provider",
  "curator.model",
  "curator.agent_model",
  "curator.api_key",
  "curator.openai_base_url",
];

/** One result per provider, so none is shown for another. OpenRouter and a server share a provider id. */
function checkKey(settings: Settings): string {
  const kind = aiKind(settings);
  return kind === "key" ? settingString(settings, "curator.provider") : kind;
}

/**
 * The one AI in use. `#connection-llm` is where other pages send someone to connect or change it.
 */
export function AiConnection({ settings }: { settings: Settings }) {
  const plans = usePlans();
  const changed = usePlansChanged();
  const queryClient = useQueryClient();
  const plan = plans.data?.plan ?? null;
  const signIn = plans.data?.sign_in ?? null;
  useSignInDone(signIn);

  const inUse = aiKind(settings);
  const name = aiName(settings, plan);
  // What the saved connection is, so nothing said about one is shown for another.
  const identity = inUse === "plan" ? `plan:${plan?.id ?? ""}` : `${checkKey(settings)}:${settingString(settings, "curator.openai_base_url")}`;

  const [changingFrom, setChangingFrom] = useState<string>();
  const [picked, setPicked] = useState<AiChoice>();
  const signingIn = signInUnderWay(signIn) || signIn?.phase === "failed";
  const open = inUse === "none" || signingIn || changingFrom === identity;
  const choice = picked ?? (signingIn ? "plan" : inUse === "none" ? null : inUse);

  // Where focus goes once the picker shuts: the heading after connecting, Change after Cancel.
  const heading = useRef<HTMLHeadingElement>(null);
  const changeButton = useRef<HTMLButtonElement>(null);
  const cancelled = useRef(false);
  const wasOpen = useRef(open);
  useEffect(() => {
    if (wasOpen.current && !open) (cancelled.current ? changeButton : heading).current?.focus();
    wasOpen.current = open;
    if (!open) cancelled.current = false;
  }, [open]);
  const close = () => {
    setChangingFrom(undefined);
    setPicked(undefined);
  };
  const cancel = () => {
    cancelled.current = true;
    close();
  };

  // A plan's test runs its program and counts against the plan's limits, so only a press starts one.
  const test = useQuery({
    // A plan's result is its own: another plan must not be shown it.
    queryKey: [AI_CHECK, checkKey(settings), inUse === "plan" ? (plan?.id ?? "") : ""],
    queryFn: () => (inUse === "plan" ? api.testPlan() : api.testConnection("llm")),
    enabled: inUse !== "none" && inUse !== "plan",
    staleTime: 60_000,
    retry: false,
  });
  const [askedFor, setAskedFor] = useState<string>();
  const asked = askedFor === identity;

  const saved = (result: ConnectionTestResult, values: Settings) => {
    // Just tested, so it isn't tested again.
    queryClient.setQueryData([AI_CHECK, checkKey({ ...settings, ...values }), ""], result);
    close();
    setAskedFor(undefined);
    changed();
  };
  const signedIn = (result: { ok: boolean; message?: string }) =>
    saved({ ...result, message: result.message ?? "" }, {
      "curator.provider": "openai_compatible",
      "curator.openai_base_url": "https://openrouter.ai/api/v1",
    });

  const [confirmingFor, setConfirmingFor] = useState<string>();
  const confirming = confirmingFor === identity;
  const reset = useResetSettings();
  const [unconfirmed, setUnconfirmed] = useState("");
  const signOut = useMutation({
    mutationFn: (_plan: Plan) => api.signOutOfPlan(),
    onSuccess: ({ revoked }, was) => {
      setUnconfirmed(revoked ? "" : planWords(was).site);
      setConfirmingFor(undefined);
      changed();
    },
  });
  const remove = () => {
    close();
    queryClient.removeQueries({ queryKey: [AI_CHECK] });
    if (inUse === "plan" && plan) signOut.mutate(plan);
    else reset.mutate(AI_KEYS, { onSuccess: () => changed() });
  };

  const ended = inUse === "plan" && plan?.connected === false;
  const failed = ended || test.isError || test.data?.ok === false;
  const state = failed
    ? { label: ended ? "signed out" : "connection failed", tone: "text-destructive-text" }
    : test.data?.ok || (inUse === "plan" && plan?.connected)
      ? { label: "connected", tone: "text-success" }
      : { label: test.isFetching ? "checking…" : "not tested yet", tone: "text-muted-foreground" };

  return (
    <section
      id="connections-ai"
      aria-labelledby="connections-ai-title"
      className="scroll-mt-32 overflow-hidden rounded-lg border bg-card md:scroll-mt-8"
    >
      <div id="connection-llm" data-testid="connection-llm" className="scroll-mt-32 md:scroll-mt-8">
        <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 border-b px-4 py-3.5 sm:px-5">
          <div className="flex min-w-0 flex-wrap items-baseline gap-x-3">
            <h2 id="connections-ai-title" ref={heading} tabIndex={-1} className="text-sm font-semibold">
              AI
            </h2>
            <p className={cn("text-sm", inUse === "none" ? "text-muted-foreground" : state.tone)}>
              {inUse === "none" ? "Not connected" : `${name}, ${state.label}`}
            </p>
          </div>
          {inUse !== "none" &&
            (confirming ? (
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-sm text-muted-foreground">Remove? AI features will stop.</span>
                <Button variant="destructive" size="sm" onClick={remove} loading={reset.isPending || signOut.isPending}>
                  Remove
                </Button>
                <Button variant="ghost" size="sm" onClick={() => setConfirmingFor(undefined)}>
                  Keep
                </Button>
              </div>
            ) : (
              <div className="flex flex-wrap items-center gap-1.5">
                {!signingIn && (
                  <Button
                    ref={changeButton}
                    variant="ghost"
                    size="sm"
                    aria-expanded={open}
                    onClick={() => {
                      if (open) return cancel();
                      setPicked(undefined);
                      setChangingFrom(identity);
                    }}
                  >
                    Change
                  </Button>
                )}
                <Button
                  variant="outline"
                  size="sm"
                  loading={test.isFetching}
                  onClick={() => {
                    setAskedFor(identity);
                    void test.refetch();
                  }}
                >
                  {!test.isFetching && <PlugZap aria-hidden="true" />}
                  Test
                </Button>
                <Button
                  variant="ghost"
                  size="sm"
                  className="text-muted-foreground hover:text-destructive-text"
                  onClick={() => {
                    reset.reset();
                    signOut.reset();
                    setConfirmingFor(identity);
                  }}
                >
                  Remove
                </Button>
              </div>
            ))}
        </div>
        <div className="space-y-3 px-4 py-4 sm:px-5">
          {reset.isError && <MutationAlert error={reset.error} fallback="Couldn’t remove it. Try again." />}
          {signOut.isError && <MutationAlert error={signOut.error} fallback="Couldn’t sign out. Try again." />}
          {unconfirmed && <SignOutUnconfirmed site={unconfirmed} />}
          {open ? (
            <>
              <AiConnect
                settings={settings}
                choice={choice}
                onChoose={(next) => setPicked(next === "none" ? undefined : next)}
                onSaved={saved}
                onSignedIn={signedIn}
                onCancel={cancel}
              />
              {inUse !== "none" && !signingIn && (
                <Button type="button" variant="ghost" size="sm" onClick={cancel}>
                  Cancel
                </Button>
              )}
            </>
          ) : ended && plan ? (
            <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-warning">
              {plan.title} signed you out, so AI features have stopped.
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  setPicked("plan");
                  setChangingFrom(identity);
                }}
              >
                Sign in again
              </Button>
            </div>
          ) : inUse === "plan" ? (
            <PlanPanel view="details" />
          ) : (
            <>
              {inUse === "server" && (
                <p className="break-words text-sm text-muted-foreground">
                  {settingString(settings, "curator.openai_base_url")}
                </p>
              )}
              <Models
                // A form reads its values once, so newly saved models need a new one.
                key={`${identity}/${settingString(settings, "curator.model")}/${settingString(settings, "curator.agent_model")}`}
                choice={inUse}
                settings={settings}
                onSaved={() => {
                  void queryClient.invalidateQueries({ queryKey: [AI_CHECK] });
                  changed();
                }}
              />
            </>
          )}
          {!open &&
            (test.isError ? (
              <TestResult error={test.error} />
            ) : (
              // A passing check is the status above, unless the owner asked for it.
              test.data && !test.isFetching && (asked || !test.data.ok) && <TestResult result={test.data} />
            ))}
        </div>
      </div>
      {inUse !== "none" && (
        <div className="border-t">
          <AiSearchSetting settings={settings} />
        </div>
      )}
    </section>
  );
}

const MODEL: ConnectionField = {
  key: "curator.model",
  label: "Model (blank = a sensible default)",
  kind: "model",
  placeholder: "e.g. claude-haiku-4-5",
};

/** The models of the connection in use. */
function Models({
  choice,
  settings,
  onSaved,
}: {
  choice: "key" | "openrouter" | "server";
  settings: Settings;
  onSaved: () => void;
}) {
  const claude =
    settingString(settings, "curator.provider") === "anthropic"
      ? " With Claude and no model above, it uses Claude Haiku 5.5."
      : "";
  return (
    <ConnectionCard
      service="llm"
      title={AI_CHOICES[choice].title}
      purpose={AI_CHOICES[choice].line}
      glyph={null}
      summary=""
      settings={settings}
      fields={[
        MODEL,
        {
          key: "curator.agent_model",
          label: "Model for AI rows",
          kind: "model",
          blankNote: `Blank uses the model above.${claude}`,
        },
      ]}
      // Not saved, since nothing here is fresh: it says whose models to list, and with which saved key.
      base={{
        "curator.provider": settingString(settings, "curator.provider"),
        "curator.api_key": settingString(settings, "curator.api_key"),
        "curator.openai_base_url": settingString(settings, "curator.openai_base_url"),
      }}
      form={{ onSaved }}
    />
  );
}
