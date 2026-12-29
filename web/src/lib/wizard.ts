import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "./api";
import { queryKeys, useSetupState } from "./queries";
import type { WizardAnswers } from "./rows/row-wizard";
import type { SetupState } from "./types";

export const TOTAL_STEPS = 7;

/** Zero-based positions in {@link WIZARD_STEPS} that the shell treats specially. */
export const TMDB_STEP = 2;
export const CUSTOMIZE_STEP = 5;

export type CuratorProvider =
  | "anthropic"
  | "openai"
  // Every self-hosted runtime (Ollama, llama.cpp, LM Studio, vLLM, LocalAI) plus hosted OpenAI-API
  // gateways.
  | "openai_compatible"
  | "google"
  | "none";

/** The wizard's persisted blob — round-tripped through /api/setup/state. */
interface WizardData {
  plex_url?: string;
  server_name?: string;
  /** Step 1 gate: the server was probed and linked. */
  linked?: boolean;
  history_source?: "tautulli" | "plex";
  /** Step 2 gate: a working TMDB key is on file (recommendations are impossible without one). */
  tmdb_set?: boolean;
  /** Step 3 gate: a curator card was chosen (None counts). */
  curator_provider?: CuratorProvider;
  /**
   * Step 3 gate: a key/URL provider was saved AND passed its test. "none" needs no key, so it's
   * ready the moment it's picked. Choosing a paid provider's card is NOT enough — without this the
   * run silently degrades to heuristic mode with a key the user believes is active.
   */
  curator_ready?: boolean;
  /** Step 3's card, where `curator_provider` can't say it: the sign-ins, and a server of one's own. */
  ai_choice?: "chatgpt" | "openrouter" | "server";
  customized?: boolean;
  /** What the owner changed in "Choose your rows". */
  rowAnswers?: WizardAnswers;
  /** The rows "Choose your rows" gave its defaults to, so going back can still change their posters. */
  setup_rows?: number[];
  /** Step 5 has had its say on who is on (everyone pre-selected, or the owner's own choice), so a
   *  return to it must not switch anyone on again. */
  users_preselected?: boolean;
  /** Resume the exact first run after refresh; do not offer another build while it is running. */
  first_run_id?: number;
}

interface WizardStepMeta {
  title: string;
  /** The one-line "what & why" shown under every step title. */
  why: string;
}

export const WIZARD_STEPS: readonly WizardStepMeta[] = [
  {
    title: "Welcome",
    why: "Give each person on your Plex server their own rows, picked from what they watch.",
  },
  {
    title: "Connect Plex",
    why: "Sign in with the Plex account that owns your server. Shortlist reads watch history and writes rows to it.",
  },
  {
    title: "Add a free TMDB key",
    why: "Shortlist uses TMDB (The Movie Database) to find titles similar to what each person watches. The key is free.",
  },
  {
    title: "Connect an AI (optional)",
    why: "Ask Shortlist questions, describe a row in your own words, and let AI search the web for picks.",
  },
  {
    title: "Users",
    why: "Choose who gets a nightly row.",
  },
  {
    title: "Choose your rows",
    why: "Choose the rows to start with.",
  },
  {
    title: "First run",
    why: "Build the rows you chose for everyone who is switched on.",
  },
];

export function clampStep(step: number): number {
  if (!Number.isFinite(step)) return 0;
  return Math.min(Math.max(Math.trunc(step), 0), TOTAL_STEPS - 1);
}

/** Whether Next is allowed to leave `step` given what the wizard knows. */
export function canLeaveStep(step: number, data: WizardData): boolean {
  switch (step) {
    case 1:
      return data.linked === true;
    // TMDB is how Shortlist finds similar titles; without a key every run dies at the first user.
    case 2:
      return data.tmdb_set === true;
    // "none" is a first-class choice (heuristic mode) and is ready the moment it's picked. A
    // key/URL provider must have been saved AND passed its test — picking the card alone must not
    // open the gate, or the run silently degrades to heuristic mode with a key that was never saved.
    case 3:
      // A sign-in saves no provider until it finishes, so one saved earlier must not open the gate.
      if (data.ai_choice === "chatgpt" || data.ai_choice === "openrouter") return data.curator_ready === true;
      return data.curator_provider === "none" || data.curator_ready === true;
    default:
      return true;
  }
}

export interface WizardApi {
  /** False until the saved setup state is read (resume-on-refresh). */
  loaded: boolean;
  step: number;
  data: WizardData;
  canProceed: boolean;
  next: () => void;
  back: () => void;
  update: (patch: Partial<WizardData>) => void;
  /** Marks setup completed on the server, then hands onComplete the address to leave for. Rejects,
   *  without calling it, when the server refuses or the save never arrives. */
  complete: (to?: string) => Promise<void>;
}

/** Where the wizard is: what a save stores, and what a refresh resumes from. */
interface Position {
  step: number;
  data: WizardData;
}

function resume(saved: SetupState): Position {
  return { step: clampStep(saved.step), data: (saved.state as WizardData) ?? {} };
}

function toSetupState({ step, data }: Position, completed: boolean): SetupState {
  return { step, state: data as Record<string, unknown>, completed };
}

/**
 * Wizard state machine: owns the current step + persisted data blob, resumes from the saved setup state,
 * and writes progress back on every transition so a refresh resumes mid-wizard.
 *
 * It reads that state from the query the setup page has already loaded and shows errors for, so there is
 * no second read to fail and leave a blank wizard saving over the stored progress.
 */
export function useWizard(onComplete?: (to: string) => void): WizardApi {
  const queryClient = useQueryClient();
  const saved = useSetupState();
  const [position, setPosition] = useState<Position | null>(() => (saved.data ? resume(saved.data) : null));
  // Taken once: from then on this hook owns the position, and a background refetch must not move it.
  if (position === null && saved.data) setPosition(resume(saved.data));

  // Written by `move` as well as after each render, so two changes in one handler build on each other.
  const positionRef = useRef(position);
  // Assigned in an effect rather than during render — see the note in lib/sse.ts. Safe because
  // onCompleteRef is only read from the finish handler, which runs after the commit.
  const onCompleteRef = useRef(onComplete);
  useEffect(() => {
    positionRef.current = position;
    onCompleteRef.current = onComplete;
  });

  // One scope, so each save waits for the one before it and an older one can never land last.
  const { mutate: save, mutateAsync: saveAndWait } = useMutation({
    mutationFn: (state: SetupState) => api.putSetupState(state),
    scope: { id: "setup-state" },
  });

  const move = useCallback(
    (to: Position) => {
      positionRef.current = to;
      setPosition(to);
      const state = toSetupState(to, false);
      // The setup page can unmount and remount the wizard, which then resumes from the cache.
      queryClient.setQueryData(queryKeys.setupState, state);
      // Best-effort: the next successful save carries the same data.
      save(state);
    },
    [queryClient, save],
  );

  const update = useCallback(
    (patch: Partial<WizardData>) => {
      const current = positionRef.current;
      if (current) move({ ...current, data: { ...current.data, ...patch } });
    },
    [move],
  );

  const goTo = useCallback(
    (offset: 1 | -1) => {
      const current = positionRef.current;
      if (!current || (offset === 1 && !canLeaveStep(current.step, current.data))) return;
      const step = clampStep(current.step + offset);
      if (step !== current.step) move({ ...current, step });
    },
    [move],
  );
  const next = useCallback(() => goTo(1), [goTo]);
  const back = useCallback(() => goTo(-1), [goTo]);

  const complete = useCallback(async (to = "/") => {
    const current = positionRef.current;
    if (!current) return;
    // The cache is left to onComplete: `completed` there redirects, so it has to go in with the navigation.
    await saveAndWait(toSetupState(current, true));
    onCompleteRef.current?.(to);
  }, [saveAndWait]);

  const step = position?.step ?? 0;
  const data = position?.data ?? {};
  return {
    loaded: position !== null,
    step,
    data,
    canProceed: canLeaveStep(step, data),
    next,
    back,
    update,
    complete,
  };
}
