import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { BlurSaveField } from "@/components/user-detail/blur-save-field";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { UserPatch } from "@/lib/types";
import { makeUser } from "@/test/user-fixtures";

const patchUser = vi.hoisted(() => vi.fn<(id: number, patch: UserPatch) => Promise<unknown>>());

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { patchUser: (id: number, patch: UserPatch) => patchUser(id, patch) } };
});

describe("BlurSaveField", () => {
  it("says why a value was not saved, and keeps what was typed", async () => {
    patchUser.mockRejectedValue(new ApiError(422, "That tag is too long."));
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <BlurSaveField
          user={makeUser({ id: 9 })}
          field="nickname"
          id="nickname"
          label="Nickname"
          placeholder=""
          maxLength={40}
          help="Shown in row names."
          errorText="Couldn't save this name."
        />
      </QueryClientProvider>,
    );

    await userEvent.type(screen.getByLabelText("Nickname"), "Ellie");
    await userEvent.tab();

    expect(await screen.findByRole("alert")).toHaveTextContent("That tag is too long.");
    expect(screen.getByLabelText("Nickname")).toHaveValue("Ellie");
    expect(screen.queryByText(/^saved$/i)).toBeNull();
  });
});
