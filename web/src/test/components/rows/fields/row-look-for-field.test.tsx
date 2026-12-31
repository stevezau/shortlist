import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { RowLookForField } from "@/components/rows/fields/row-look-for-field";
import type * as Api from "@/lib/api";
import { blankInput } from "@/lib/rows/collections";

const getSettings = vi.fn();
const getPlans = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return { ...actual, api: { getSettings: () => getSettings(), getPlans: () => getPlans() } };
});

const WITH_KEY = { "curator.provider": "anthropic", "curator.anthropic.api_key": "•••••" };
const WITH_PLAN = { "curator.provider": "plan" };

const typed: string[] = [];

function Field({ words }: { words: string }) {
  const [input, setInput] = useState({ ...blankInput(), trailer_row: true, agent_prompt: words });
  return (
    <RowLookForField
      input={input}
      set={(patch) => {
        typed.push(patch.agent_prompt ?? "");
        setInput((prev) => ({ ...prev, ...patch }));
      }}
    />
  );
}

function show(settings: object, plan: object | null, words = "") {
  getSettings.mockResolvedValue(settings);
  getPlans.mockResolvedValue({ plan });
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <Field words={words} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const box = () => screen.getByRole("textbox", { name: "Tell the AI what to look for" });

beforeEach(() => {
  typed.length = 0;
});

describe("RowLookForField", () => {
  it.each([
    ["an API key", WITH_KEY, null],
    ["a plan", WITH_PLAN, { id: "claude", title: "Claude", connected: true }],
  ])("takes the owner's words with %s", async (_name, settings, plan) => {
    show(settings, plan);
    await userEvent.type(box(), "Nothing scary.");
    expect(typed.at(-1)).toBe("Nothing scary.");
    expect(box()).toHaveAccessibleDescription("Leave it empty to go by what each person watches.");
  });

  it.each([
    ["there is no AI", {}, null],
    ["the plan's sign-in has ended", WITH_PLAN, { id: "claude", title: "Claude", connected: false }],
  ])("points to Connections when %s, and leaves nothing to type into", async (_name, settings, plan) => {
    show(settings, plan);
    expect(await screen.findByRole("link", { name: "Connect one" })).toHaveAttribute("href", "/settings#connections");
    expect(box()).toBeDisabled();
  });

  it("lets words already saved be changed after the AI is gone", async () => {
    show({}, null, "Nothing scary.");
    expect(await screen.findByRole("link", { name: "Connect one" })).toBeVisible();
    expect(box()).toBeEnabled();
  });
});
