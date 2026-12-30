import { useEffect, useRef } from "react";

import { AiConnect } from "@/components/ai/ai-connect";
import { MutationAlert } from "@/components/mutation-alert";
import { settingString } from "@/lib/format";
import { aiKind, type AiChoice } from "@/lib/providers";
import { usePlans, useSaveSettings, useSettings } from "@/lib/queries";
import type { CuratorProvider } from "@/lib/wizard";

import type { StepProps } from "./step-props";

/**
 * Step 3: connect an AI, or none. Keys are BYO, stored encrypted at rest server-side, and redacted in the UI
 * after save. "No AI" is a proudly first-class choice, not a degraded mode.
 */
export function StepCurator({ data, update }: StepProps) {
  const settings = useSettings();
  const plans = usePlans();
  const save = useSaveSettings();
  const saved = settings.data ?? {};
  const inUse = aiKind(saved);
  // What is saved, else an API key.
  const choice = data.ai_choice ?? (inUse === "none" ? "key" : inUse);

  const planReady = plans.data?.plan?.connected === true && plans.data.plan.in_use;
  useEffect(() => {
    if (choice !== "plan" || plans.data === undefined) return;
    if (planReady !== Boolean(data.curator_ready)) update({ curator_ready: planReady });
  }, [choice, plans.data, planReady, data.curator_ready, update]);

  // A sign-in that answers after another choice was picked must not open Next for that one.
  const choiceRef = useRef(choice);
  useEffect(() => {
    choiceRef.current = choice;
  });

  const closeNext = () => {
    if (data.curator_ready) update({ curator_ready: false });
  };
  const choose = (next: AiChoice | "none") => {
    if (next === choice) return;
    if (next === "none") {
      update({ ai_choice: next, curator_provider: "none", curator_ready: true });
      save.mutate({ "curator.provider": "none" });
      return;
    }
    update({ ai_choice: next, curator_ready: false });
  };

  return (
    <div className="space-y-4">
      <AiConnect
        setup
        settings={saved}
        choice={choice}
        onChoose={choose}
        connected={data.curator_ready === true}
        // A key or server saved anyway is the owner's answer too, so Next opens on either.
        onSaved={(_result, values) =>
          update({
            ai_choice: choice,
            curator_provider: settingString(values, "curator.provider") as CuratorProvider,
            curator_ready: true,
          })
        }
        onSignedIn={(result) => {
          if (choiceRef.current !== "openrouter") return;
          update({ ai_choice: "openrouter", curator_provider: "openai_compatible", curator_ready: result.ok });
        }}
        onEdit={closeNext}
      />
      <p className="text-sm text-muted-foreground">
        Already use an AI app such as Claude Code or Codex? It can also set up rows and change settings in Shortlist for
        you. Connect it after your first run.
      </p>
      {save.isError && <MutationAlert error={save.error} fallback="Couldn’t save that. Try again." />}
    </div>
  );
}
