import { useMutation } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useId, useState, type ClipboardEvent, type FormEvent, type ReactNode } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { TestResult } from "@/components/test-result";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { api } from "@/lib/api";
import { useFinishOpenRouterSignIn } from "@/lib/queries";

import { useFocusOnReturn } from "./use-focus-on-return";

/** Open OpenRouter, then take back the code it shows. The server keeps the key that code buys. */
export function OpenRouterSignIn({
  onBegin,
  onFinished,
  connected = false,
  beside,
}: {
  onBegin?: () => void;
  onFinished?: (result: { ok: boolean }) => void;
  /** Already signed in, said until a sign-in here answers for itself. */
  connected?: boolean;
  /** A line beside the first button. */
  beside?: ReactNode;
}) {
  const codeId = useId();
  const [code, setCode] = useState("");
  const { field, leave, forget } = useFocusOnReturn();
  const start = useMutation({ mutationFn: api.startOpenRouterSignIn });
  const finish = useFinishOpenRouterSignIn((result) => {
    setCode("");
    start.reset();
    onFinished?.(result);
  });

  const begin = () => {
    finish.reset();
    setCode("");
    forget();
    onBegin?.();
    start.mutate();
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (code.trim()) finish.mutate(code.trim());
  };

  const paste = (event: ClipboardEvent) => {
    const pasted = event.clipboardData.getData("text").trim();
    forget();
    if (!pasted || finish.isPending) return;
    event.preventDefault();
    setCode(pasted);
    finish.mutate(pasted);
  };

  return (
    <div className="space-y-3">
      {!start.data && (
        <div className="flex flex-wrap items-center gap-3">
          {beside && <span className="text-sm text-muted-foreground">{beside}</span>}
          <Button type="button" variant="outline" loading={start.isPending} onClick={begin}>
            Continue with OpenRouter
          </Button>
        </div>
      )}
      {start.isError && <MutationAlert error={start.error} fallback="Couldn’t start the sign-in. Try again." />}
      {start.data && (
        <form onSubmit={submit} className="space-y-3">
          <Button asChild variant="outline" size="sm">
            <a href={start.data.url} target="_blank" rel="noreferrer" onClick={leave}>
              Open OpenRouter
              <ExternalLink aria-hidden="true" />
            </a>
          </Button>
          <div className="space-y-2">
            <Label htmlFor={codeId} className="block font-normal">
              Paste the code OpenRouter shows you
            </Label>
            <div className="flex flex-wrap gap-2">
              <Input
                ref={field}
                id={codeId}
                value={code}
                autoComplete="off"
                spellCheck={false}
                className="min-w-0 flex-1 basis-56"
                onPaste={paste}
                onChange={(event) => setCode(event.target.value)}
              />
              <Button type="submit" loading={finish.isPending} disabled={!code.trim()}>
                Finish sign-in
              </Button>
            </div>
          </div>
          {/* An expired sign-in's message asks for this button by name. */}
          <Button type="button" variant="ghost" size="sm" onClick={begin}>
            {finish.isError ? "Continue with OpenRouter" : "Start again"}
          </Button>
        </form>
      )}
      {finish.isError && <MutationAlert error={finish.error} fallback="Couldn’t finish the sign-in. Try again." />}
      {finish.data ? (
        <TestResult result={finish.data} />
      ) : (
        connected && !start.data && <TestResult result={{ ok: true, message: "OpenRouter is connected." }} />
      )}
    </div>
  );
}
