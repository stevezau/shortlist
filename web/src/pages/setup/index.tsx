import { useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ArrowRight } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Navigate, useNavigate } from "react-router";

import { ErrorState } from "@/components/query-boundary";
import { Wordmark } from "@/components/brand";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import { resolveArea } from "@/lib/auth";
import { queryKeys, useSession, useSetupState } from "@/lib/queries";
import { CUSTOMIZE_STEP, TMDB_STEP, TOTAL_STEPS, useWizard, WIZARD_STEPS } from "@/lib/wizard";

import { StepConnect } from "./step-connect";
import { StepCurator } from "./step-curator";
import { StepCustomize } from "./step-customize";
import { StepFirstRun } from "./step-first-run";
import { StepTmdb } from "./step-tmdb";
import { StepUsers } from "./step-users";
import { StepWelcome } from "./step-welcome";
import type { StepHeader, StepProps } from "./step-props";
import type { SetupState } from "@/lib/types";

const STEP_COMPONENTS: readonly ((props: StepProps) => ReactNode)[] = [
  StepWelcome,
  StepConnect,
  StepTmdb,
  StepCurator,
  StepUsers,
  StepCustomize,
  StepFirstRun,
];

/** `onLeave` is told before the saved state reads completed, so the page's guard does not redirect first. */
function Wizard({ onLeave }: { onLeave: () => void }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const wizard = useWizard((to) => {
    onLeave();
    // The app gate reads this cache as soon as the address changes, long before a refetch can answer.
    queryClient.setQueryData<SetupState>(queryKeys.setupState, (state) => state && { ...state, completed: true });
    navigate(to, { replace: true });
    void queryClient.invalidateQueries({ queryKey: queryKeys.setupState });
  });

  const [header, setHeader] = useState<StepHeader | null>(null);
  // What Next waits for, said beside it. Kept by the step on screen, and never saved.
  const [waitingFor, setWaitingFor] = useState<string | null>(null);

  if (!wizard.loaded) {
    return <Skeleton className="mx-auto mt-16 h-96 w-full max-w-2xl" />;
  }

  const meta = WIZARD_STEPS[wizard.step];
  const Step = STEP_COMPONENTS[wizard.step];
  const canGoOn = wizard.canProceed && waitingFor === null;
  if (!meta || !Step) return null;

  return (
    <main className={`mx-auto w-full px-5 py-6 sm:px-10 sm:py-8 ${wizard.step === CUSTOMIZE_STEP ? "max-w-[1110px]" : "max-w-2xl"}`}>
      <header className="mb-7">
        <div className="flex items-center justify-between gap-3">
          <div className="flex items-center gap-3"><Wordmark size="sm" /><span className="text-sm text-muted-foreground">setup</span></div>
          <p className="text-sm text-muted-foreground">{header?.stepLabel ?? `Step ${wizard.step + 1} of ${TOTAL_STEPS}`}</p>
        </div>
        <div
          role="progressbar"
          aria-valuemin={1}
          aria-valuemax={TOTAL_STEPS}
          aria-valuenow={wizard.step + 1}
          aria-label={`Setup step ${wizard.step + 1} of ${TOTAL_STEPS}`}
          className="mb-8 mt-5 flex gap-1.5"
        >
          {WIZARD_STEPS.map((step, index) => (
            <div
              key={step.title}
              className={
                index === wizard.step
                  ? "h-[3px] flex-1 rounded-full bg-foreground"
                  : index < wizard.step ? "h-[3px] flex-1 rounded-full bg-foreground/40" : "h-[3px] flex-1 rounded-full bg-muted"
              }
            />
          ))}
        </div>
        <div>
          <div className="mb-2 flex flex-wrap items-center gap-x-3 gap-y-1">
            <h1 className="text-[28px] font-semibold leading-tight tracking-tight sm:text-3xl">
              {header?.title ?? meta.title}
            </h1>
            {header?.badge && <Badge variant={header.badge.variant}>{header.badge.text}</Badge>}
          </div>
          {/* Once linked, the Connect step has nothing left to ask. */}
          {!(Step === StepConnect && wizard.data.linked) && (
            <p className="max-w-xl text-[13px] leading-relaxed text-muted-foreground sm:text-sm">{header?.why ?? meta.why}</p>
          )}
        </div>
      </header>

      <Step
        data={wizard.data}
        update={wizard.update}
        next={wizard.next}
        complete={wizard.complete}
        back={wizard.back}
        setHeader={setHeader}
        setWaitingFor={setWaitingFor}
      />

      {wizard.step > 0 && wizard.step < TOTAL_STEPS - 1 && wizard.step !== CUSTOMIZE_STEP && (
        <footer className="mt-8 flex items-center justify-between border-t pt-4">
          <Button variant="ghost" onClick={wizard.back}>
            <ArrowLeft aria-hidden="true" />
            Back
          </Button>
          <div className="flex flex-wrap items-center justify-end gap-4">
            {wizard.step === TMDB_STEP && !wizard.canProceed && (
              <span className="text-sm text-muted-foreground">Next unlocks when the key tests OK</span>
            )}
            {waitingFor !== null && <span className="text-sm text-muted-foreground">{waitingFor}</span>}
            {/* Amber only once it is the button to press. */}
            <Button variant={canGoOn ? "default" : "outline"} onClick={wizard.next} disabled={!canGoOn}>
              Next
              <ArrowRight aria-hidden="true" />
            </Button>
          </div>
        </footer>
      )}
      {wizard.step === TOTAL_STEPS - 1 && (
        <footer className="mt-8 border-t pt-4">
          <Button variant="ghost" onClick={wizard.back}>
            <ArrowLeft aria-hidden="true" />
            Back
          </Button>
        </footer>
      )}
    </main>
  );
}

/** Route guard + the wizard itself. */
export function SetupPage() {
  const session = useSession();
  const setup = useSetupState();
  // The wizard that just finished navigates to its own destination; "/" here would overwrite it.
  const [leaving, setLeaving] = useState(false);

  if (session.isPending || setup.isPending) {
    return <Skeleton className="mx-auto mt-16 h-96 w-full max-w-2xl" />;
  }
  // Only with nothing to show: a failed refetch must not unmount a half-finished wizard.
  if (session.data === undefined) {
    return (
      <div className="mx-auto mt-16 max-w-2xl px-4">
        <ErrorState
          error={session.error}
          onRetry={() => void session.refetch()}
        />
      </div>
    );
  }

  const area = resolveArea(
    session.data.authenticated,
    setup.data?.completed ?? false,
    session.data.login_required,
  );
  if (area === "login") return <Navigate to="/login" replace />;
  if (setup.data === undefined) return <div className="mx-auto mt-16 max-w-2xl px-4"><ErrorState error={setup.error} onRetry={() => void setup.refetch()} /></div>;
  if (area === "app" && !leaving) return <Navigate to="/" replace />;

  return <Wizard onLeave={() => setLeaving(true)} />;
}
