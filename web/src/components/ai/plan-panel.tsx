import { useMutation } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useEffect, useId, useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { TestResult } from "@/components/test-result";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { planWords, signInUnderWay } from "@/lib/plans";
import { usePlanModels, usePlans, usePlansChanged, usePlanSignIn, useSavePlan } from "@/lib/queries";
import type { Plan, PlanSignIn as SignIn } from "@/lib/types";

import { PlanSignIn } from "./plan-sign-in";

/** The owner's AI plan: which one, signing in to it, and what it may do. The same in setup and in Settings. */
export function PlanPanel({ onBegin }: { onBegin?: () => void }) {
  const plans = usePlans();
  const changed = usePlansChanged();
  // The plan someone is moving from. Once they are signed in to another one it no longer matches.
  const [leaving, setLeaving] = useState("");
  // Whose sign-out the company didn't confirm.
  const [unconfirmed, setUnconfirmed] = useState("");
  const signOut = useMutation({
    mutationFn: (_plan: Plan) => api.signOutOfPlan(),
    onSuccess: ({ revoked }, plan) => {
      setUnconfirmed(revoked ? "" : planWords(plan).site);
      setLeaving("");
      changed();
    },
  });

  const signIn = plans.data?.sign_in ?? null;
  const done = signIn?.phase === "done";
  useEffect(() => {
    if (done) changed();
  }, [done, changed]);

  if (plans.isPending) return <Skeleton className="h-9 w-48" role="status" aria-label="Loading your AI plan" />;
  if (plans.isError) return <ErrorState compact error={plans.error} onRetry={() => void plans.refetch()} />;

  const { plan } = plans.data;
  // It has its own Cancel, which is what closes it.
  const signingIn = signInUnderWay(signIn) || signIn?.phase === "failed";
  const choosing = !plan?.connected || leaving === plan.id || signingIn;
  const signOutButton = plan && (
    <Button type="button" variant="outline" size="sm" loading={signOut.isPending} onClick={() => signOut.mutate(plan)}>
      Sign out{!plan.connected && ` of ${plan.title}`}
    </Button>
  );

  return (
    <div className="space-y-3">
      {plan && !plan.connected && (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-warning">
          {plan.title} signed you out. Sign in again.
          {signOutButton}
        </div>
      )}
      {unconfirmed && (
        <p role="alert" className="max-w-prose text-sm text-warning">
          You’re signed out here, but {unconfirmed} may still list the sign-in. You can remove it in your {unconfirmed}{" "}
          account settings.
        </p>
      )}
      {plan?.connected && (
        <Connected
          key={plan.id}
          plan={plan}
          signIn={done && signIn.id === plan.id ? signIn : null}
          choosing={choosing}
          signOutButton={signOutButton}
          onChange={signingIn ? undefined : () => setLeaving(leaving === plan.id ? "" : plan.id)}
        />
      )}
      {signOut.isError && <MutationAlert error={signOut.error} fallback="Couldn’t sign out. Try again." />}
      {choosing && (
        <PlanSignIn
          plans={plans.data}
          onBegin={() => {
            setUnconfirmed("");
            onBegin?.();
          }}
          onCancel={() => setLeaving("")}
        />
      )}
    </div>
  );
}

function Connected({
  plan,
  signIn,
  choosing,
  signOutButton,
  onChange,
}: {
  plan: Plan;
  /** The sign-in that has just made it. */
  signIn: SignIn | null;
  choosing: boolean;
  signOutButton: React.ReactNode;
  /** Undefined while a sign-in to another plan is on screen. */
  onChange?: () => void;
}) {
  const modelId = useId();
  const waitingId = useId();
  const { cancel } = usePlanSignIn();
  const models = usePlanModels(plan);
  const save = useSavePlan();
  const test = useMutation({ mutationFn: api.testPlan });
  const listed = models.data ?? [];
  // A saved model the list doesn't have still shows, so the box never names another one.
  const gone = plan.model !== "" && !listed.some(({ id }) => id === plan.model);
  const { usage } = planWords(plan);

  return (
    <div className="space-y-3">
      {signIn && (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border bg-elevated p-3">
          <div className="min-w-0 flex-1 space-y-1 text-sm">
            <p>You’re using your {plan.title} plan.</p>
            {signIn.message && <p className="text-warning">{signIn.message}</p>}
          </div>
          <Button type="button" size="sm" onClick={() => cancel.mutate()}>
            Got it
          </Button>
        </div>
      )}
      {plan.account && <p className="text-sm text-muted-foreground [overflow-wrap:anywhere]">{plan.account}</p>}
      <div className="flex flex-wrap items-end gap-2">
        <div className="min-w-0 flex-1 basis-56 space-y-1">
          <Label htmlFor={modelId}>Model</Label>
          <Select
            id={modelId}
            value={plan.model}
            disabled={save.isPending}
            onChange={(event) => save.mutate({ model: event.target.value })}
          >
            <option value="">Sensible default</option>
            {gone && <option value={plan.model}>{plan.model}</option>}
            {listed.map(({ id, name }) => (
              <option key={id} value={id}>
                {name}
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
      {plan.undecided ? (
        <div role="group" aria-labelledby={waitingId} className="space-y-2 rounded-lg border border-warning/40 bg-warning/5 p-3 text-sm">
          <p id={waitingId}>
            Scheduled rows are waiting since the last sign-in. Can they use this {plan.title} plan?
          </p>
          <div className="flex gap-2">
            <Button type="button" size="sm" disabled={save.isPending} onClick={() => save.mutate({ background: true })}>
              Yes
            </Button>
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={save.isPending}
              onClick={() => save.mutate({ background: false })}
            >
              No
            </Button>
          </div>
        </div>
      ) : (
        <label className="flex cursor-pointer items-center gap-2 text-sm">
          <input
            type="checkbox"
            className="size-4 shrink-0 accent-primary"
            checked={save.isPending ? (save.variables.background ?? plan.background) : plan.background}
            disabled={save.isPending}
            onChange={(event) => save.mutate({ background: event.target.checked })}
          />
          Let scheduled rows for everyone use your {plan.title} plan
        </label>
      )}
      {save.isError && <MutationAlert error={save.error} fallback="Couldn’t save that. Try again." />}
      <div className="flex flex-wrap items-center gap-2">
        {signOutButton}
        {onChange && (
          <Button type="button" variant="ghost" size="sm" aria-expanded={choosing} onClick={onChange}>
            Change plan
          </Button>
        )}
        {usage && (
          <a
            href={usage}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 text-sm underline underline-offset-2 hover:text-foreground"
          >
            Manage usage
            <ExternalLink aria-hidden="true" className="size-3.5" />
          </a>
        )}
      </div>
    </div>
  );
}
