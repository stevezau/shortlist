import type { UseMutationResult } from "@tanstack/react-query";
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
export function PasteBackForm({
  name,
  url,
  finish,
  onFinished,
  onRestart,
  onCancel,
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
  url: string;
  finish: UseMutationResult<unknown, Error, string>;
  onFinished?: () => void;
  onRestart: () => void;
  onCancel?: () => void;
  /** What the box asks for. */
  label: string;
  placeholder?: string;
  /** Whether what was pasted is everything the sign-in needs, so it can be sent. */
  isWhole?: (pasted: string) => boolean;
  /** Lays out the link and the box, where the page needs explaining. */
  children?: (open: ReactNode, paste: ReactNode) => ReactNode;
}) {
  const fieldId = useId();
  const [text, setText] = useState("");
  const { field, leave, forget } = useFocusOnReturn();

  const send = (value: string) =>
    finish.mutate(value, {
      onSuccess: () => {
        setText("");
        onFinished?.();
      },
    });

  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (text.trim()) send(text.trim());
  };

  const paste = (event: ClipboardEvent) => {
    const pasted = event.clipboardData.getData("text").trim();
    forget();
    if (!pasted || !isWhole(pasted) || finish.isPending) return;
    event.preventDefault();
    setText(pasted);
    send(pasted);
  };

  const restart = () => {
    finish.reset();
    setText("");
    forget();
    onRestart();
  };

  return (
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
              placeholder={placeholder}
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
      {finish.isError && <MutationAlert error={finish.error} fallback="Couldn’t finish the sign-in. Try again." />}
      <div className="flex flex-wrap gap-2">
        {/* An expired sign-in's message asks for this button by name. */}
        <Button type="button" variant="ghost" size="sm" onClick={restart}>
          Start again
        </Button>
        {onCancel && (
          <Button type="button" variant="ghost" size="sm" onClick={onCancel}>
            Cancel
          </Button>
        )}
      </div>
    </form>
  );
}
