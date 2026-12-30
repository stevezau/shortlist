import { useCallback, useEffect, useRef, useState } from "react";

import { apiErrorMessage, streamAsk, type AskBugReport, type AskEvent } from "@/lib/api";

/** One line of the conversation. It lives in this tab only; a later question sends the recent ones back. */
export interface AskTurn {
  id: number;
  role: "owner" | "assistant";
  text: string;
  changeIds: string[];
  error: string | null;
  stopped?: boolean;
  bugReport?: AskBugReport | null;
  privateReport?: boolean;
}

/** The server's own limits on what one question may carry. */
export const ASK_MESSAGE_MAX = 2000;
const HISTORY_TURNS = 12;
const HISTORY_TEXT_MAX = 4000;

export function useAsk() {
  const [turns, setTurns] = useState<AskTurn[]>([]);
  const [draft, setDraft] = useState("");
  /** Whether the draft is a question another page asked, still to be sent. */
  const [waiting, setWaiting] = useState(false);
  /** What the running question says it is doing, or null when none is running. */
  const [status, setStatus] = useState<string | null>(null);
  const [dismissed, setDismissed] = useState<ReadonlySet<string>>(new Set());
  const running = useRef<AbortController | null>(null);
  const nextId = useRef(0);

  useEffect(() => () => running.current?.abort(), []);

  const add = (turn: Partial<AskTurn> & Pick<AskTurn, "role">) => {
    const id = nextId.current++;
    setTurns((all) => [...all, { id, text: "", changeIds: [], error: null, ...turn }]);
  };

  /** Asks what is in the box, or ``question`` when another page asks it. */
  const send = async (page: string, question = draft) => {
    const text = question.trim();
    if (!text || running.current) return;
    const controller = new AbortController();
    running.current = controller;
    const messages = [
      ...turns.filter((turn) => turn.text).slice(-HISTORY_TURNS),
      { role: "owner" as const, text },
    ].map((turn) => ({ role: turn.role, text: turn.text.slice(0, HISTORY_TEXT_MAX) }));
    add({ role: "owner", text });
    setDraft("");
    setWaiting(false);
    setStatus("Thinking…");
    try {
      await streamAsk(
        // It would be public, so nothing asked after a private report may write one about the same thing.
        { messages, page, private_report: turns.some((turn) => turn.privateReport) },
        (event: AskEvent) => {
          if (controller.signal.aborted) return;
          if (event.type === "status") setStatus(event.text);
          else {
            add({
              role: "assistant",
              text: event.text,
              changeIds: event.change_ids,
              error: event.error,
              bugReport: event.bug_report,
              privateReport: event.private_report,
            });
          }
        },
        controller.signal,
      );
    } catch (error) {
      // Stop and Clear abort on purpose, and have already said so.
      if (!controller.signal.aborted) {
        add({ role: "assistant", error: apiErrorMessage(error, "Couldn’t ask that. Try again.") });
      }
    } finally {
      if (running.current === controller) {
        running.current = null;
        setStatus(null);
      }
    }
  };

  /** Puts another page's question in the box, to be sent once it can be. */
  const hold = (question: string) => {
    setDraft(question);
    setWaiting(true);
  };

  const abort = () => {
    running.current?.abort();
    running.current = null;
    setStatus(null);
  };

  const stop = () => {
    if (!running.current) return; // it answered as Stop was pressed
    abort();
    add({ role: "assistant", stopped: true });
  };

  const clear = () => {
    abort();
    setTurns([]);
    setDismissed(new Set());
  };

  const dismiss = useCallback((changeId: string) => setDismissed((all) => new Set(all).add(changeId)), []);

  return { turns, draft, setDraft, waiting, hold, status, busy: status !== null, send, stop, clear, dismissed, dismiss };
}

export type Ask = ReturnType<typeof useAsk>;
