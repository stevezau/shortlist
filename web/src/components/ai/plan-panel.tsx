import { useMutation } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useId, useState } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { ErrorState } from "@/components/query-boundary";
import { TestResult } from "@/components/test-result";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { Select } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { api } from "@/lib/api";
import { planWords, signInUnderWay } from "@/lib/plans";
import { usePlanModels, usePlans, usePlansChanged, usePlanSignIn, useSavePlan, useSignInDone } from "@/lib/queries";
import type { Plan, PlanSignIn as SignIn } from "@/lib/types";

import { PlanSignIn } from "./plan-sign-in";

/**
 * The owner's AI plan: which one, signing in to it, and its model. Setup shows all of it. Settings has its own
 * header, so it asks for the `details` of the plan in use, or the `sign-in` under its picker.
 */
export function PlanPanel({
  view = "all",
  replaces,
  onBegin,
  onCancel,
}: {
  view?: "all" | "details" | "sign-in";
  /** What is in use, when it isn't a plan: signing in here takes its place. */
  replaces?: string;
  onBegin?: () => void;
  onCancel?: () => void;
}) {
  const plans = usePlans();
  const changed = usePlansChanged();
  // The plan someone is moving from. Once they are signed in to another one it no longer matches.
  const [leaving, setLeaving] = useState("");
  // Whose sign-out the company didn't confirm.
  const [unconfirmed, setUnconfirmed] = useState("");
  const use = useSavePlan();
  const signOut = useMutation({
    mutationFn: (_plan: Plan) => api.signOutOfPlan(),
    onSuccess: ({ revoked }, plan) => {
      setUnconfirmed(revoked ? "" : planWords(plan).site);
      setLeaving("");
      changed();
    },
  });

  const signIn = plans.data?.sign_in ?? null;
  useSignInDone(signIn);
  const done = signIn?.phase === "done";

  if (plans.isPending) return <Skeleton className="h-9 w-48" role="status" aria-label="Loading your AI plan" />;
  if (plans.isError) return <ErrorState compact error={plans.error} onRetry={() => void plans.refetch()} />;

  const { plan } = plans.data;
  // It has its own Cancel, which is what closes it.
  const signingIn = signInUnderWay(signIn) || signIn?.phase === "failed";
  // Signed in, while something else does the work.
  const unused = plan?.connected === true && !plan.in_use && !signingIn;
  const choosing = !plan?.connected || signingIn || (plan.in_use && (view === "sign-in" || leaving === plan.id));
  const inUse = plan?.in_use ? { name: `${plan.title} plan`, planId: plan.id } : replaces ? { name: replaces } : undefined;
  const signOutButton = plan && (
    <Button type="button" variant="outline" size="sm" loading={signOut.isPending} onClick={() => signOut.mutate(plan)}>
      Sign out{!plan.connected && ` of ${plan.title}`}
    </Button>
  );

  return (
    <div className="space-y-3">
      {plan && !plan.connected && (
        <div role="alert" className="flex flex-wrap items-center gap-3 text-sm text-warning">
          {plan.in_use
            ? `${plan.title} signed you out, so AI features have stopped.`
            : `${plan.title} signed you out. Sign in again.`}
          {signOutButton}
        </div>
      )}
      {unconfirmed && <SignOutUnconfirmed site={unconfirmed} />}
      {unused && (
        <div className="space-y-2">
          <p className="text-sm">You’re signed in to {plan.title}.</p>
          <div className="flex flex-wrap items-center gap-3">
            {replaces && <span className="text-sm text-muted-foreground">This replaces {replaces}.</span>}
            <Button type="button" size="sm" loading={use.isPending} onClick={() => use.mutate({ use: true })}>
              Use this plan
            </Button>
            {signOutButton}
          </div>
          {use.isError && <MutationAlert error={use.error} fallback="Couldn’t save that. Try again." />}
        </div>
      )}
      {plan?.connected && plan.in_use && view !== "sign-in" && (
        <Connected
          key={plan.id}
          plan={plan}
          signIn={done && signIn.id === plan.id ? signIn : null}
          choosing={choosing}
          actions={view === "all"}
          signOutButton={signOutButton}
          onChange={signingIn ? undefined : () => setLeaving(leaving === plan.id ? "" : plan.id)}
        />
      )}
      {signOut.isError && <MutationAlert error={signOut.error} fallback="Couldn’t sign out. Try again." />}
      {choosing && !unused && (
        <PlanSignIn
          plans={plans.data}
          replaces={inUse}
          onBegin={() => {
            setUnconfirmed("");
            onBegin?.();
          }}
          onCancel={() => {
            setLeaving("");
            onCancel?.();
          }}
        />
      )}
    </div>
  );
}

export function SignOutUnconfirmed({ site }: { site: string }) {
  return (
    <p role="alert" className="max-w-prose text-sm text-warning">
      You’re signed out here, but {site} may still list the sign-in. You can remove it in your {site} account settings.
    </p>
  );
}

function Connected({
  plan,
  signIn,
  choosing,
  actions,
  signOutButton,
  onChange,
}: {
  plan: Plan;
  /** The sign-in that has just made it. */
  signIn: SignIn | null;
  choosing: boolean;
  /** False where the card around it has Test, Change and Remove. */
  actions: boolean;
  signOutButton: React.ReactNode;
  /** Undefined while a sign-in to another plan is on screen. */
  onChange?: () => void;
}) {
  const modelId = useId();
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
            onChange={(event) => {
              test.reset(); // Another model may answer differently.
              save.mutate({ model: event.target.value });
            }}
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
        {actions && (
          <Button type="button" variant="outline" loading={test.isPending} onClick={() => test.mutate()}>
            Test
          </Button>
        )}
      </div>
      {models.isError && <MutationAlert error={models.error} fallback="Couldn’t list models. Try again." />}
      <TestResult result={test.data} error={test.error} />
      {save.isError && <MutationAlert error={save.error} fallback="Couldn’t save that. Try again." />}
      <div className="flex flex-wrap items-center gap-2">
        {actions && signOutButton}
        {actions && onChange && (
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
