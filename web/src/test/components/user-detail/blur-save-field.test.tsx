import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { BlurSaveField } from "@/components/user-detail/blur-save-field";
import type * as ApiModule from "@/lib/api";
import { ApiError } from "@/lib/api";
import type { UserPatch } from "@/lib/types";
import { makeUser } from "@/test/support/user-fixtures";

const { patchUser } = vi.hoisted(() => ({ patchUser: vi.fn() }));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return { ...actual, api: { patchUser: (id: number, patch: UserPatch) => patchUser(id, patch) } };
});

const SARAH = makeUser({ id: 4, username: "sarah", display_name: "Sarah" });

function renderField() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <BlurSaveField
        user={SARAH}
        field="nickname"
        id="nickname"
        label="Nickname"
        placeholder="Sarah"
        maxLength={40}
        help="Used in row names."
        errorText="Couldn’t save this nickname. Try again."
      />
    </QueryClientProvider>,
  );
}

const box = () => screen.getByRole("textbox", { name: "Nickname" });

describe("BlurSaveField", () => {
  beforeEach(() => {
    patchUser.mockReset();
    patchUser.mockResolvedValue(SARAH);
  });

  it("says Saved only while the box still holds what was saved", async () => {
    renderField();
    await userEvent.type(box(), "Saz");
    await userEvent.tab();
    expect(await screen.findByText(/^saved$/i)).toBeInTheDocument();

    await userEvent.type(box(), "zy");

    expect(screen.queryByText(/^saved$/i)).not.toBeInTheDocument();
  });

  it("offers Try again for a failed save, and then says it saved", async () => {
    patchUser.mockRejectedValueOnce(new ApiError(503, "Shortlist is busy."));
    renderField();
    await userEvent.type(box(), "Saz");
    await userEvent.tab();
    expect(await screen.findByRole("alert")).toHaveTextContent("Shortlist is busy.");
    expect(box()).toHaveValue("Saz");
    expect(screen.queryByText(/^saved$/i)).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Try again" }));

    await waitFor(() => expect(patchUser).toHaveBeenCalledTimes(2));
    expect(patchUser).toHaveBeenLastCalledWith(4, { nickname: "Saz" });
    expect(await screen.findByText(/^saved$/i)).toBeInTheDocument();
  });
});
