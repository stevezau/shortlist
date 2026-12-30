import { aiKind, aiName, type AiChoice } from "@/lib/providers";
import { usePlans } from "@/lib/queries";
import type { ConnectionTestResult, Settings } from "@/lib/types";

import { AiPicker } from "./ai-picker";
import { KeyForm, ServerForm } from "./connect-forms";
import { OpenRouterSignIn } from "./openrouter-sign-in";
import { PlanPanel } from "./plan-panel";

/** The picker and what each choice asks for. Setup and Settings both show exactly this. */
export function AiConnect({
  settings,
  choice,
  onChoose,
  setup = false,
  connected = false,
  onSaved,
  onSignedIn,
  onEdit,
  onCancel,
}: {
  settings: Settings;
  choice: AiChoice | "none" | null;
  onChoose: (choice: AiChoice | "none") => void;
  /** Setup also offers none, and has no card around it to manage a signed-in plan with. */
  setup?: boolean;
  /** Setup's OpenRouter sign-in, already done. */
  connected?: boolean;
  /** A key or server is saved; `result` is how it tested. */
  onSaved: (result: ConnectionTestResult, saved: Settings) => void;
  /** OpenRouter saved its key, and how that tested. */
  onSignedIn: (result: { ok: boolean; message?: string }) => void;
  onEdit?: () => void;
  onCancel?: () => void;
}) {
  const plan = usePlans().data?.plan ?? null;
  const inUse = aiKind(settings);
  const inUseName = aiName(settings, plan);
  // Read inside a sentence, after "This replaces".
  const replaced = inUse === "server" ? "your own server" : inUseName;
  const replaces = (other: boolean) => (inUse !== "none" && other ? `This replaces ${replaced}.` : undefined);
  const form = { settings, inUseName, onSaved, onEdit };

  return (
    <AiPicker value={choice} onChange={onChoose} withNone={setup}>
      {choice === "key" && <KeyForm {...form} replaces={replaces(inUse !== "key")} />}
      {choice === "server" && <ServerForm {...form} replaces={replaces(inUse !== "server")} />}
      {choice === "openrouter" && (
        <OpenRouterSignIn
          begin={!setup && inUse === "openrouter" ? "Sign in again" : undefined}
          beside={!setup && inUse === "openrouter" ? "Key not working?" : replaces(inUse !== "openrouter")}
          connected={connected}
          onBegin={onEdit}
          onFinished={onSignedIn}
        />
      )}
      {choice === "plan" && (
        <PlanPanel
          view={setup ? "all" : "sign-in"}
          replaces={inUse === "plan" || inUse === "none" ? undefined : replaced}
          onBegin={onEdit}
          onCancel={onCancel}
        />
      )}
    </AiPicker>
  );
}
