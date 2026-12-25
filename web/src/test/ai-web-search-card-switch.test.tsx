import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { AiWebSearchCard } from "@/components/settings/ai-web-search-card";

describe("AiWebSearchCard switch and Exa key", () => {
  it("says when no Exa key is saved", () => {
    render(<AiWebSearchCard settings={{ "llm_web.search_provider": "exa" }} enabled onToggle={() => {}} />);
    expect(screen.getByText(/No Exa API key is saved yet\./)).toBeVisible();
  });

  it("turns the source on and off from its switch", async () => {
    const onToggle = vi.fn();
    render(<AiWebSearchCard settings={{}} enabled={false} onToggle={onToggle} />);
    await userEvent.click(screen.getByRole("switch", { name: "Enable AI web search" }));
    expect(onToggle).toHaveBeenCalledOnce();
  });
});
