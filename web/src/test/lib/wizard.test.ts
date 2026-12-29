import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import { createElement, type ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import {
  canLeaveStep,
  clampStep,
  TOTAL_STEPS,
  useWizard,
  WIZARD_STEPS,
} from "@/lib/wizard";

vi.mock("@/lib/api", () => ({
  api: {
    getSetupState: vi.fn(),
    putSetupState: vi.fn(),
  },
}));

const { api } = await import("@/lib/api");
const getSetupState = vi.mocked(api.getSetupState);
const putSetupState = vi.mocked(api.putSetupState);

describe("clampStep", () => {
  it("keeps in-range steps and clamps everything else", () => {
    expect(clampStep(0)).toBe(0);
    expect(clampStep(TOTAL_STEPS - 1)).toBe(TOTAL_STEPS - 1);
    expect(clampStep(-3)).toBe(0);
    expect(clampStep(99)).toBe(TOTAL_STEPS - 1);
    expect(clampStep(Number.NaN)).toBe(0);
    expect(clampStep(2.9)).toBe(2);
  });
});

describe("canLeaveStep", () => {
  it("gates step 1 on a linked server", () => {
    expect(canLeaveStep(1, {})).toBe(false);
    expect(canLeaveStep(1, { linked: true })).toBe(true);
  });

  it("holds Next for a sign-in that hasn't finished, even with None saved before it", () => {
    for (const ai_choice of ["chatgpt", "openrouter"] as const) {
      expect(canLeaveStep(3, { curator_provider: "none", ai_choice })).toBe(false);
      expect(canLeaveStep(3, { curator_provider: "none", ai_choice, curator_ready: true })).toBe(true);
    }
  });

  it("gates step 3: None is ready at once, a key provider needs a passing test", () => {
    expect(canLeaveStep(3, {})).toBe(false);
    expect(canLeaveStep(3, { curator_provider: "none" })).toBe(true);
    // Picking a key provider's card alone must NOT open the gate — the key isn't saved/tested yet,
    // so proceeding would silently run in heuristic mode with an AI the user thinks is active.
    expect(canLeaveStep(3, { curator_provider: "anthropic" })).toBe(false);
    expect(
      canLeaveStep(3, { curator_provider: "anthropic", curator_ready: true }),
    ).toBe(true);
    // A failed test leaves it not-ready.
    expect(
      canLeaveStep(3, { curator_provider: "anthropic", curator_ready: false }),
    ).toBe(false);
  });

  it("leaves the ungated steps open", () => {
    for (const step of [0, 4, 5, 6]) {
      expect(canLeaveStep(step, {})).toBe(true);
    }
  });

  it("will not leave the history step without a TMDB key", () => {
    // Without one there is nothing to recommend FROM: every run dies at the first user.
    expect(canLeaveStep(2, {})).toBe(false);
    expect(canLeaveStep(2, { history_source: "plex" })).toBe(false);
    expect(canLeaveStep(2, { tmdb_set: true })).toBe(true);
  });
});

/** The hook over a fresh query cache, or over one another mount has already written. */
function mountWizard(onComplete?: () => void, client = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children);
  return { client, ...renderHook(() => useWizard(onComplete), { wrapper }) };
}

describe("useWizard", () => {
  beforeEach(() => {
    vi.resetAllMocks();
    putSetupState.mockResolvedValue({ step: 0, state: {}, completed: false });
  });

  it("resumes step and data from the persisted setup state", async () => {
    getSetupState.mockResolvedValue({
      step: 3,
      state: { linked: true, server_name: "Home Server" },
      completed: false,
    });

    const { result } = mountWizard();
    await waitFor(() => expect(result.current.loaded).toBe(true));

    expect(result.current.step).toBe(3);
    expect(result.current.data).toEqual({ linked: true, server_name: "Home Server" });
  });

  it("writes nothing while the saved state cannot be read", async () => {
    getSetupState.mockRejectedValue(new Error("boom"));

    const { result, client } = mountWizard();
    await waitFor(() => expect(client.getQueryState(["setup", "state"])?.status).toBe("error"));
    act(() => result.current.next());
    act(() => result.current.update({ linked: true }));

    expect(result.current.loaded).toBe(false);
    expect(putSetupState).not.toHaveBeenCalled();
  });

  it("resumes a remounted wizard from the last step it moved to, without another read", async () => {
    getSetupState.mockResolvedValue({ step: 0, state: {}, completed: false });
    const first = mountWizard();
    await waitFor(() => expect(first.result.current.loaded).toBe(true));
    act(() => first.result.current.next());
    first.unmount();

    const second = mountWizard(undefined, first.client);

    expect(second.result.current.step).toBe(1);
    expect(getSetupState).toHaveBeenCalledOnce();
  });

  it("sends each save only after the one before it has answered", async () => {
    getSetupState.mockResolvedValue({ step: 4, state: {}, completed: false });
    let answer: () => void = () => {};
    putSetupState.mockImplementationOnce(
      (state) => new Promise((resolve) => (answer = () => resolve(state))),
    );
    const { result } = mountWizard();
    await waitFor(() => expect(result.current.loaded).toBe(true));

    act(() => result.current.next());
    act(() => result.current.next());
    await waitFor(() => expect(putSetupState).toHaveBeenCalledTimes(1));
    act(() => answer());

    await waitFor(() => expect(putSetupState).toHaveBeenCalledTimes(2));
    expect(putSetupState.mock.calls.map(([state]) => state.step)).toEqual([5, 6]);
  });

  it("does not call onComplete when the server refuses to finish setup", async () => {
    getSetupState.mockResolvedValue({ step: 6, state: {}, completed: false });
    putSetupState.mockRejectedValue(new Error("No people are synced yet."));
    const onComplete = vi.fn();
    const { result } = mountWizard(onComplete);
    await waitFor(() => expect(result.current.loaded).toBe(true));

    await expect(act(() => result.current.complete())).rejects.toThrow("No people are synced yet.");

    expect(onComplete).not.toHaveBeenCalled();
  });

  it("advances on next() and persists the new step", async () => {
    getSetupState.mockResolvedValue({ step: 0, state: {}, completed: false });
    const { result } = mountWizard();
    await waitFor(() => expect(result.current.loaded).toBe(true));

    act(() => result.current.next());

    expect(result.current.step).toBe(1);
    await waitFor(() => expect(putSetupState).toHaveBeenCalledWith({
      step: 1,
      state: {},
      completed: false,
    }));
  });

  it("refuses to advance past a gated step", async () => {
    getSetupState.mockResolvedValue({ step: 1, state: {}, completed: false });
    const { result } = mountWizard();
    await waitFor(() => expect(result.current.loaded).toBe(true));

    act(() => result.current.next());

    expect(result.current.step).toBe(1);
    expect(result.current.canProceed).toBe(false);
    expect(putSetupState).not.toHaveBeenCalled();
  });

  it("advances a gated step once its condition is met", async () => {
    getSetupState.mockResolvedValue({ step: 1, state: {}, completed: false });
    const { result } = mountWizard();
    await waitFor(() => expect(result.current.loaded).toBe(true));

    act(() => result.current.update({ linked: true }));
    act(() => result.current.next());

    expect(result.current.step).toBe(2);
  });

  it("floors back() at step 0", async () => {
    getSetupState.mockResolvedValue({ step: 0, state: {}, completed: false });
    const { result } = mountWizard();
    await waitFor(() => expect(result.current.loaded).toBe(true));

    act(() => result.current.back());

    expect(result.current.step).toBe(0);
    expect(putSetupState).not.toHaveBeenCalled();
  });

  it("merges update() patches and persists them at the current step", async () => {
    getSetupState.mockResolvedValue({
      step: 2,
      state: { linked: true },
      completed: false,
    });
    const { result } = mountWizard();
    await waitFor(() => expect(result.current.loaded).toBe(true));

    act(() => result.current.update({ history_source: "tautulli" }));

    expect(result.current.data).toEqual({
      linked: true,
      history_source: "tautulli",
    });
    await waitFor(() => expect(putSetupState).toHaveBeenCalledWith({
      step: 2,
      state: { linked: true, history_source: "tautulli" },
      completed: false,
    }));
  });

  it("marks setup completed and then calls onComplete", async () => {
    getSetupState.mockResolvedValue({
      step: 6,
      state: { linked: true },
      completed: false,
    });
    const onComplete = vi.fn();
    const { result } = mountWizard(onComplete);
    await waitFor(() => expect(result.current.loaded).toBe(true));

    await act(() => result.current.complete());

    expect(putSetupState).toHaveBeenCalledWith({
      step: 6,
      state: { linked: true },
      completed: true,
    });
    expect(onComplete).toHaveBeenCalledExactlyOnceWith("/");
    // onComplete must run after the persistence attempt settled.
    expect(putSetupState.mock.invocationCallOrder[0]).toBeLessThan(
      onComplete.mock.invocationCallOrder[0] ?? Infinity,
    );
  });

  it("has one entry per step", () => {
    expect(WIZARD_STEPS).toHaveLength(TOTAL_STEPS);
  });
});
