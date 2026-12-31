import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { UserEmail } from "@/components/user-detail/user-email";
import type * as Api from "@/lib/api";
import type { User } from "@/lib/types";
import { makeUser } from "@/test/support/user-fixtures";

const getSettings = vi.fn();
const patchUser = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: {
      getSettings: () => getSettings(),
      patchUser: (id: number, patch: unknown) => patchUser(id, patch),
    },
  };
});

function show(audience: string, user: Partial<User> = {}, more: Record<string, unknown> = {}) {
  getSettings.mockResolvedValue({ "email.audience": audience, ...more });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <UserEmail user={makeUser({ enabled: true, ...user })} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return screen.getByRole("switch", { name: "Email them" });
}

beforeEach(() => {
  getSettings.mockReset();
  patchUser.mockReset().mockResolvedValue({});
});

describe("A person's email switch", () => {
  it.each([
    ["everyone", null, true],
    ["everyone", false, false],
    ["chosen", null, false],
    ["chosen", true, true],
  ])("with %s and %s shows whether they would get it, and saves the opposite", async (audience, picks, on) => {
    const toggle = show(audience, { email_picks: picks });
    await waitFor(() => expect(toggle).toBeEnabled());
    expect(toggle).toHaveAttribute("aria-checked", String(on));
    await userEvent.click(toggle);
    expect(patchUser).toHaveBeenCalledWith(expect.any(Number), { email_picks: !on });
  });

  it("saves an address typed for them when the field is left", async () => {
    show("everyone");

    await userEvent.type(screen.getByRole("textbox", { name: "Email address" }), "sarah@example.net");
    await userEvent.tab();

    expect(patchUser).toHaveBeenCalledWith(expect.any(Number), { email_address: "sarah@example.net" });
  });

  it("takes more than one address in the same box, and says how", async () => {
    show("everyone");
    const box = screen.getByRole("textbox", { name: "Email address" });
    expect(screen.getByText(/For more than one, put ; between them\./)).toBeVisible();
    // A box for one email address would refuse the semicolon on a phone.
    expect(box).not.toHaveAttribute("type", "email");

    await userEvent.type(box, "joe@example.com; debra@example.com");
    await userEvent.tab();

    expect(patchUser).toHaveBeenCalledWith(expect.any(Number), {
      email_address: "joe@example.com; debra@example.com",
    });
  });

  it("shows as on for the emails about their requests while nobody gets the picks email, and switches them off", async () => {
    const toggle = show("nobody", { email_picks: null }, { "email.on_ready": true });
    await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "true"));
    await userEvent.click(toggle);
    expect(patchUser).toHaveBeenCalledWith(expect.any(Number), { email_picks: false });
  });

  it("says nobody gets the email yet, and what to do", async () => {
    const toggle = show("nobody", { email_picks: true });
    expect(await screen.findByText("Nobody gets the email yet. Choose who does there.")).toBeVisible();
    expect(toggle).toBeDisabled();
    expect(toggle).toHaveAttribute("aria-checked", "false");
  });
});
