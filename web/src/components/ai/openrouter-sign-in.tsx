import { useMutation } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { TestResult } from "@/components/test-result";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { useFinishOpenRouterSignIn } from "@/lib/queries";

import { PasteBackForm } from "./paste-back-form";

/** Open OpenRouter, then take back the code it shows. The server keeps the key that code buys. */
export function OpenRouterSignIn({
  begin: beginLabel = "Continue with OpenRouter",
  onBegin,
  onFinished,
  connected = false,
  beside,
}: {
  /** The first button, where it isn't the first sign-in. */
  begin?: string;
  onBegin?: () => void;
  onFinished?: (result: { ok: boolean }) => void;
  /** Already signed in, said until a sign-in here answers for itself. */
  connected?: boolean;
  /** A line beside the first button. */
  beside?: ReactNode;
}) {
  const [again, setAgain] = useState(false);
  const start = useMutation({ mutationFn: api.startOpenRouterSignIn });
  const finish = useFinishOpenRouterSignIn((result) => {
    setAgain(false);
    onFinished?.(result);
  });

  const begin = () => {
    finish.reset();
    setAgain(true);
    onBegin?.();
    start.mutate();
  };

  return (
    <div className="space-y-3">
      {start.data ? (
        <PasteBackForm
          name="OpenRouter"
          url={start.data.url}
          finish={finish}
          onFinished={start.reset}
          onRestart={begin}
          label="Paste the code OpenRouter shows you"
        />
      ) : (
        <div className="flex flex-wrap items-center gap-3">
          {beside && <span className="text-sm text-muted-foreground">{beside}</span>}
          <Button type="button" variant="outline" loading={start.isPending} onClick={begin}>
            {beginLabel}
          </Button>
        </div>
      )}
      {start.isError && <MutationAlert error={start.error} fallback="Couldn’t start the sign-in. Try again." />}
      {finish.data ? (
        <TestResult result={finish.data} />
      ) : (
        connected && !again && <TestResult result={{ ok: true, message: "OpenRouter is connected." }} />
      )}
    </div>
  );
}
