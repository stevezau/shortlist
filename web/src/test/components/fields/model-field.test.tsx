import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { ModelField } from "@/components/fields/model-field";

describe("ModelField when the model list can't be read", () => {
  it("says to choose Custom…, which is what reveals the box", async () => {
    render(<ModelField id="model" value="" models={[]} loading={false} error onChange={vi.fn()} />);

    expect(screen.getByRole("alert")).toHaveTextContent("choose Custom… and type its name");
    expect(screen.queryByRole("textbox")).toBeNull();

    await userEvent.selectOptions(screen.getByRole("combobox"), "Custom…");
    expect(screen.getByRole("textbox", { name: "Custom model id" })).toBeInTheDocument();
  });
});
