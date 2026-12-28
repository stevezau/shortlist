import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { ASK_MESSAGE_MAX, useAsk } from "@/lib/hooks/use-ask";

const { streamAsk } = vi.hoisted(() => ({ streamAsk: vi.fn<typeof ApiModule.streamAsk>() }));

vi.mock("@/lib/api", async (importOriginal) => ({ ...(await importOriginal<typeof ApiModule>()), streamAsk }));

function answerWith(text: string) {
  streamAsk.mockImplementation((_body, onEvent) => {
    onEvent({ type: "done", text, change_ids: [], tokens: 1, error: null });
    return Promise.resolve();
  });
}

async function ask(result: { current: ReturnType<typeof useAsk> }, text: string) {
  act(() => result.current.setDraft(text));
  await act(() => result.current.send("/rows"));
}

const sent = () => streamAsk.mock.lastCall![0].messages;

describe("useAsk", () => {
  beforeEach(() => {
    streamAsk.mockReset();
  });

  it("sends the earlier messages with a second question", async () => {
    answerWith("Two rows.");
    const { result } = renderHook(useAsk);

    await ask(result, "How many rows?");
    await ask(result, "Which is new?");

    expect(sent()).toEqual([
      { role: "owner", text: "How many rows?" },
      { role: "assistant", text: "Two rows." },
      { role: "owner", text: "Which is new?" },
    ]);
  });

  it("sends the last 12 turns and the new question", async () => {
    answerWith("Yes.");
    const { result } = renderHook(useAsk);

    for (let n = 1; n <= 8; n++) await ask(result, `Question ${n}`);

    expect(sent()).toHaveLength(13);
    expect(sent()[0]).toEqual({ role: "owner", text: "Question 2" });
    expect(sent().at(-1)).toEqual({ role: "owner", text: "Question 8" });
  });

  it("cuts a long earlier answer to 4000 characters", async () => {
    answerWith("a".repeat(5000));
    const { result } = renderHook(useAsk);

    await ask(result, "q".repeat(ASK_MESSAGE_MAX));
    await ask(result, "And?");

    expect(sent().map((message) => message.text.length)).toEqual([ASK_MESSAGE_MAX, 4000, 4]);
  });

  it("Clear forgets the conversation", async () => {
    answerWith("Two rows.");
    const { result } = renderHook(useAsk);
    await ask(result, "How many rows?");

    act(() => result.current.clear());
    await ask(result, "Which is new?");

    expect(sent()).toEqual([{ role: "owner", text: "Which is new?" }]);
  });
});
