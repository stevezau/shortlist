import { useMutation, type UseMutationResult } from "@tanstack/react-query";
import { ExternalLink } from "lucide-react";
import { useId, useState, type ClipboardEvent, type FormEvent, type ReactNode } from "react";

import { MutationAlert } from "@/components/mutation-alert";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";

import { useFocusOnReturn } from "./use-focus-on-return";

/**
 * A sign-in on another company's page that ends with something to copy: open the page, paste back what it
 * shows. A whole paste finishes it without another press.
 */
export function PasteBackSignIn({
  name,
  begin: beginLabel = `Continue with ${name}`,
  start: startSignIn,
  finish,
  onBegin,
  beside,
  label,
  placeholder,
  isWhole = () => true,
  children = (open, paste) => (
    <>
      {open}
      {paste}
    </>
  ),
}: {
  name: string;
  /** The first button. */
  begin?: string;
  start: () => Promise<{ url: string }>;
  finish: UseMutationResult<unknown, Error, string>;
  onBegin?: () => void;
  /** A line beside the first button. */
  beside?: ReactNode;
  /** What the box asks for. */
  label: string;
  placeholder?: (url: string) => string | undefined;
  /** Whether what was pasted is everything the sign-in needs, so it can be sent. */
  isWhole?: (pasted: string, url: string) => boolean;
  /** Lays out the link and the box, where the page needs explaining. */
  children?: (open: ReactNode, paste: ReactNode) => ReactNode;
}) {
  const fieldId = useId();
  const [text, setText] = useState("");
  const { field, leave, forget } = useFocusOnReturn();
  const start = useMutation({ mutationFn: startSignIn });
  const url = start.data?.url;

  const begin = () => {
    finish.reset();
    setText("");
    forget();
    onBegin?.();
    start.mutate();
  };

  const send = (value: string) =>
    finish.mutate(value, {
      onSuccess: () => {
        setText("");
        start.reset();
      },
    });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (text.trim()) send(text.trim());
  };

  const paste = (event: ClipboardEvent) => {
    const pasted = event.clipboardData.getData("text").trim();
    forget();
    if (!url || !pasted || !isWhole(pasted, url) || finish.isPending) return;
    event.preventDefault();
    setText(pasted);
    send(pasted);
  };

  return (
    <div className="space-y-3">
      {!url && (
        <div className="flex flex-wrap items-center gap-3">
          {beside && <span className="text-sm text-muted-foreground">{beside}</span>}
          <Button type="button" variant="outline" loading={start.isPending} onClick={begin}>
            {beginLabel}
          </Button>
        </div>
      )}
      {start.isError && <MutationAlert error={start.error} fallback="Couldn’t start the sign-in. Try again." />}
      {url && (
        <form onSubmit={submit} className="space-y-3">
          {children(
            <Button asChild variant="outline" size="sm">
              <a href={url} target="_blank" rel="noreferrer" onClick={leave}>
                Open {name}
                <ExternalLink aria-hidden="true" />
              </a>
            </Button>,
            <div className="space-y-2">
              <Label htmlFor={fieldId} className="block font-normal">
                {label}
              </Label>
              <div className="flex flex-wrap gap-2">
                <Input
                  ref={field}
                  id={fieldId}
                  value={text}
                  placeholder={placeholder?.(url)}
                  autoComplete="off"
                  spellCheck={false}
                  className="min-w-0 flex-1 basis-56"
                  onPaste={paste}
                  onChange={(event) => setText(event.target.value)}
                />
                <Button type="submit" loading={finish.isPending} disabled={!text.trim()}>
                  Finish sign-in
                </Button>
              </div>
            </div>,
          )}
          {/* An expired sign-in's message asks for this button by name. */}
          <Button type="button" variant="ghost" size="sm" onClick={begin}>
            Start again
          </Button>
        </form>
      )}
      {finish.isError && <MutationAlert error={finish.error} fallback="Couldn’t finish the sign-in. Try again." />}
    </div>
  );
}
