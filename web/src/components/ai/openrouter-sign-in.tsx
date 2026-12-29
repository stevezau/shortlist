import { useState, type ReactNode } from "react";

import { TestResult } from "@/components/test-result";
import { api } from "@/lib/api";
import { useFinishOpenRouterSignIn } from "@/lib/queries";

import { PasteBackSignIn } from "./paste-back-sign-in";

/** Open OpenRouter, then take back the code it shows. The server keeps the key that code buys. */
export function OpenRouterSignIn({
  begin,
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
  const finish = useFinishOpenRouterSignIn((result) => {
    setAgain(false);
    onFinished?.(result);
  });
  return (
    <div className="space-y-3">
      <PasteBackSignIn
        name="OpenRouter"
        begin={begin}
        start={api.startOpenRouterSignIn}
        finish={finish}
        onBegin={() => {
          setAgain(true);
          onBegin?.();
        }}
        beside={beside}
        label="Paste the code OpenRouter shows you"
      />
      {finish.data ? (
        <TestResult result={finish.data} />
      ) : (
        connected && !again && <TestResult result={{ ok: true, message: "OpenRouter is connected." }} />
      )}
    </div>
  );
}
