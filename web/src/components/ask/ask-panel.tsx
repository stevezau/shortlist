import { Loader2, Send, Square } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { Link, useLocation } from "react-router";

import { AskAnswer } from "@/components/ask/ask-answer";
import { AskBugReportCard } from "@/components/ask/ask-bug-report-card";
import { AskChangeCard } from "@/components/ask/ask-change-card";
import { AskPrivateReportCard } from "@/components/ask/ask-private-report-card";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { Textarea } from "@/components/ui/textarea";
import { acceptNotice, noticeAccepted } from "@/lib/ask-notice";
import { ASK_MESSAGE_MAX, type Ask } from "@/lib/hooks/use-ask";
import { findProvider } from "@/lib/providers";
import { planWords } from "@/lib/plans";

const SUGGESTIONS = [
  "Which row do people watch most?",
  "Why was a title picked for someone?",
  "How do I change when rows update?",
  "Set up a Christmas row",
  "Something isn’t working. Is it a bug?",
];

/** ``provider`` is a saved provider's id, or "plan:" and a plan's id: both have a "google". */
function providerName(provider: string): string {
  if (provider === "openai_compatible") return "your local or OpenAI-compatible server";
  if (provider.startsWith("plan:")) {
    const id = provider.slice("plan:".length);
    return planWords({ id, title: id }).company;
  }
  return findProvider(provider)?.label ?? provider;
}

/** The right-hand "Ask Shortlist" sheet. The conversation is held by the shell, so closing keeps it. */
export function AskPanel({
  ask,
  available,
  provider,
  open,
  onClose,
}: {
  ask: Ask;
  /** Whether an AI is connected. Without one the panel says how to connect it. */
  available: boolean;
  provider: string;
  open: boolean;
  onClose: () => void;
}) {
  const { pathname } = useLocation();
  /** The provider accepted just now, for a browser that keeps no storage. */
  const [accepted, setAccepted] = useState<string | null>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const answerRef = useRef<HTMLDivElement>(null);
  const opener = useRef<HTMLElement | null>(null);
  const unlocked = available && (accepted === provider || noticeAccepted(provider));

  const last = ask.turns.at(-1);
  const answered = last?.role === "assistant";
  useEffect(() => {
    if (!open) return;
    // A long answer is read from its first line, so stop there and not at its end.
    if (answered) answerRef.current?.scrollIntoView({ block: "start" });
    else endRef.current?.scrollIntoView({ block: "end" });
  }, [open, answered, ask.turns.length, ask.status]);

  const accept = () => {
    acceptNotice(provider);
    setAccepted(provider);
    // A question another page asked has been waiting in the box for this.
    void ask.send(pathname);
    // The box is still disabled until this renders.
    setTimeout(() => inputRef.current?.focus());
  };

  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    if (unlocked) void ask.send(pathname);
  };

  const onKeyDown = (event: KeyboardEvent) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) submit(event);
  };

  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent
        aria-describedby={undefined}
        className="inset-y-0 left-auto right-0 top-0 flex h-dvh w-full max-w-full translate-x-0 translate-y-0 flex-col gap-0 rounded-none border-y-0 border-r-0 bg-card p-0 motion-reduce:animate-none sm:w-[28rem] sm:rounded-none"
        // There is no single trigger (the sidebar and the phone header each have one), so remember which.
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          opener.current = document.activeElement as HTMLElement | null;
          const first = inputRef.current?.disabled ? document.getElementById("ask-first") : inputRef.current;
          first?.focus();
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          opener.current?.focus();
        }}
      >
        <div className="flex min-h-14 items-center justify-between gap-2 border-b py-2 pl-4 pr-12">
          <DialogTitle className="text-base">Ask Shortlist</DialogTitle>
          {ask.turns.length > 0 && (
            <Button
              variant="ghost"
              size="sm"
              onClick={() => {
                ask.clear();
                inputRef.current?.focus();
              }}
            >
              Clear
            </Button>
          )}
        </div>

        <div className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4">
          {!available && (
            <div className="space-y-3 rounded-lg border bg-background p-4">
              <p className="text-sm">
                Ask Shortlist needs an AI to answer you. Sign in with ChatGPT, Claude, GitHub Copilot, Grok or Google AI, or
                connect OpenRouter, an API key or your own AI server.
              </p>
              <Button id="ask-first" size="sm" asChild>
                <Link to="/settings/connections#connections-ai" onClick={onClose}>
                  Connect an AI
                </Link>
              </Button>
            </div>
          )}
          {!available && (
            <p className="text-sm text-muted-foreground">
              Something not working?{" "}
              <Link
                to="/issue"
                onClick={onClose}
                className="font-medium text-foreground underline underline-offset-4"
              >
                Have an issue?
              </Link>{" "}
              can check for the cause without an AI.
            </p>
          )}
          {available && !unlocked && (
            <div className="space-y-3 rounded-lg border bg-background p-4">
              <p className="text-sm">
                Questions about people send their names and what they watched to {providerName(provider)}. Questions
                about problems send recent alerts, errors, failed jobs and the last runs, which can name people.
              </p>
              <Button id="ask-first" size="sm" onClick={accept}>
                OK
              </Button>
            </div>
          )}
          {/* Not beside a question already waiting for the notice above. */}
          {ask.turns.length === 0 && (unlocked || !ask.draft) && (
            <div className="flex flex-col items-start gap-2">
              {SUGGESTIONS.map((suggestion) => (
                <Button
                  key={suggestion}
                  variant="outline"
                  size="sm"
                  className="h-auto whitespace-normal py-2 text-left"
                  disabled={!unlocked}
                  onClick={() => {
                    ask.setDraft(suggestion);
                    inputRef.current?.focus();
                  }}
                >
                  {suggestion}
                </Button>
              ))}
            </div>
          )}
          <div role="log" className="space-y-4">
            {ask.turns.map((turn) =>
              turn.role === "owner" ? (
                <p
                  key={turn.id}
                  className="ml-8 whitespace-pre-wrap rounded-lg bg-elevated px-3 py-2 text-sm [overflow-wrap:anywhere]"
                >
                  {turn.text}
                </p>
              ) : (
                <div key={turn.id} ref={turn === last ? answerRef : undefined} className="scroll-mt-4 space-y-3">
                  {turn.text && <AskAnswer markdown={turn.text} onNavigate={onClose} />}
                  {turn.stopped && <p className="text-sm text-muted-foreground">Stopped.</p>}
                  {turn.error && (
                    <p role="alert" className="text-sm text-destructive-text">
                      {turn.error}
                    </p>
                  )}
                  {turn.bugReport && <AskBugReportCard report={turn.bugReport} />}
                  {turn.privateReport && <AskPrivateReportCard />}
                  {turn.changeIds.map((changeId) => (
                    <AskChangeCard
                      key={changeId}
                      changeId={changeId}
                      dismissed={ask.dismissed.has(changeId)}
                      onDismiss={() => ask.dismiss(changeId)}
                      onNavigate={onClose}
                    />
                  ))}
                </div>
              ),
            )}
          </div>
          {/* Always mounted: screen readers miss a live region that arrives with its text. */}
          <p
            role="status"
            className={ask.status === null ? "sr-only" : "flex items-center gap-2 text-sm text-muted-foreground"}
          >
            {ask.status !== null && (
              <Loader2 aria-hidden="true" className="h-4 w-4 shrink-0 animate-spin motion-reduce:animate-none" />
            )}
            {ask.status}
          </p>
          <div ref={endRef} />
        </div>

        <form onSubmit={submit} className="flex items-end gap-2 border-t p-3">
          <Textarea
            ref={inputRef}
            aria-label="Your question"
            placeholder="Ask a question"
            rows={2}
            className="min-h-16 resize-none"
            maxLength={ASK_MESSAGE_MAX}
            disabled={!unlocked}
            value={ask.draft}
            onChange={(event) => ask.setDraft(event.target.value)}
            onKeyDown={onKeyDown}
          />
          {ask.busy ? (
            // Keyed apart from Send, so the click that stops can't also submit the form.
            <Button
              key="stop"
              type="button"
              variant="outline"
              onClick={() => {
                ask.stop();
                inputRef.current?.focus();
              }}
            >
              <Square aria-hidden="true" />
              Stop
            </Button>
          ) : (
            <Button key="send" type="submit" disabled={!unlocked || !ask.draft.trim()}>
              <Send aria-hidden="true" />
              Send
            </Button>
          )}
        </form>
      </DialogContent>
    </Dialog>
  );
}
