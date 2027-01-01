import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { RowTitlesFromField } from "@/components/rows/fields/row-titles-from-field";
import type * as Api from "@/lib/api";

const getSettings = vi.fn();
const getPlans = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return { ...actual, api: { getSettings: () => getSettings(), getPlans: () => getPlans() } };
});

function show(settings: object, value: "rows" | "ai" | "both", tokens = 0) {
  getSettings.mockResolvedValue(settings);
  getPlans.mockResolvedValue({ plan: null });
  const onChange = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RowTitlesFromField value={value} tokens={tokens} onChange={onChange} />
    </QueryClientProvider>,
  );
  return onChange;
}

const choice = (name: string) => screen.getByRole("radio", { name });

describe("RowTitlesFromField", () => {
  it("offers all three with an AI connected", async () => {
    const onChange = show({ "curator.provider": "anthropic", "curator.api_key": "•••••" }, "rows");
    expect(choice("Titles your rows found")).toBeChecked();
    await userEvent.click(choice("Both"));
    await userEvent.click(choice("Titles AI finds"));
    expect(onChange.mock.calls).toEqual([["both"], ["ai"]]);
  });

  it("says what finding titles has used, once it has used any", async () => {
    show({}, "rows");
    expect(await screen.findAllByText("This needs an AI.")).toHaveLength(2);
    expect(screen.queryByText(/tokens/)).not.toBeInTheDocument();
    cleanup();

    show({}, "ai", 123456);
    expect(await screen.findByText("Used 123,456 tokens to find titles")).toBeVisible();
  });

  it("switches the AI choices off, and says why, with none connected", async () => {
    show({}, "rows");
    expect(await screen.findAllByText("This needs an AI.")).toHaveLength(2);
    expect(choice("Titles AI finds")).toBeDisabled();
    expect(choice("Both")).toBeDisabled();
    expect(choice("Titles your rows found")).toBeEnabled();
  });

  it("lets a row be taken off the AI once it is gone", async () => {
    const onChange = show({}, "ai");
    expect(await screen.findAllByText("This needs an AI.")).toHaveLength(2);
    expect(choice("Titles AI finds")).toBeChecked();
    await userEvent.click(choice("Titles your rows found"));
    expect(onChange).toHaveBeenCalledWith("rows");
  });
});
