import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useRequestsForm } from "@/components/settings/requests/use-requests-form";
import { useWatchlistForm } from "@/components/settings/requests/use-watchlist-form";
import { WithoutAsking } from "@/components/settings/requests/without-asking";
import type * as Api from "@/lib/api";
import type { Settings } from "@/lib/types";

const putSettings = vi.fn();
const listCollections = vi.fn();

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof Api>();
  return {
    ...actual,
    api: { putSettings: (values: unknown) => putSettings(values), listCollections: () => listCollections() },
  };
});

function Question({ settings }: { settings: Settings }) {
  const requests = useRequestsForm(settings);
  return (
    <WithoutAsking
      requests={requests}
      watchlist={useWatchlistForm(settings)}
      autoSend={requests.form.autoSend}
      onAutoSend={(autoSend) => requests.set({ autoSend })}
    />
  );
}

function show(watchlist_mode: string, auto_send = false) {
  const settings = { "requests.watchlist_mode": watchlist_mode, "requests.auto_send": auto_send };
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <Question settings={settings} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const asked = () => screen.queryByRole("checkbox", { name: "Titles someone asks for" });
const NOTHING = "Nothing downloads until you press Send on the Requests page.";
const REST = "Everything else waits for you on the Requests page.";

beforeEach(() => {
  putSettings.mockReset().mockResolvedValue({});
  listCollections.mockReset().mockResolvedValue([]);
});

describe("What downloads without asking you?", () => {
  it.each([
    ["off", false, null, NOTHING],
    ["off", true, null, REST],
    ["wait", false, false, NOTHING],
    ["wait", true, false, REST],
    ["send_suggested", false, true, REST],
    ["send_suggested", true, true, REST],
    ["send_all", false, true, REST],
    ["send_all", true, true, REST],
  ])("reads %s with auto-send %s", async (mode, autoSend, ticked, line) => {
    show(mode, autoSend);
    if (ticked === null) expect(asked()).toBeNull();
    else expect((asked() as HTMLInputElement).checked).toBe(ticked);
    expect(screen.getByRole<HTMLInputElement>("checkbox", { name: "Titles your rows find" }).checked).toBe(
      autoSend,
    );
    expect(await screen.findByText(line)).toBeVisible();
  });

  it("doesn't say nothing downloads while the rows are unknown, as one may send by its own setting", () => {
    listCollections.mockReturnValue(new Promise(() => {}));
    show("wait");
    expect(screen.queryByText(NOTHING)).toBeNull();
  });

  it("starts with suggested titles only when ticked, then lets the owner widen it and set the weekly limit", async () => {
    show("wait");
    expect(screen.queryByRole("radio")).toBeNull();

    await userEvent.click(asked()!);
    expect(screen.getByRole("radio", { name: "Only if Shortlist suggested it" })).toBeChecked();
    await userEvent.click(screen.getByRole("radio", { name: "Anything they add" }));
    const weekly = screen.getByLabelText("Most titles a week for one person");
    await userEvent.clear(weekly);
    await userEvent.type(weekly, "8");
    await userEvent.tab();

    await waitFor(() => {
      const saved = Object.assign({}, ...putSettings.mock.calls.map((call) => call[0]));
      expect(saved).toEqual({ "requests.watchlist_mode": "send_all", "requests.watchlist_weekly": 8 });
    });
  });

  it("goes back to asking first when unticked, with people still able to ask", async () => {
    show("send_all");
    await userEvent.click(asked()!);
    await waitFor(() => expect(putSettings).toHaveBeenCalledWith({ "requests.watchlist_mode": "wait" }));
    expect(asked()).not.toBeChecked();
  });

  it("counts the rows that send on their own, until every row does", async () => {
    listCollections.mockResolvedValue([
      { enabled: true, req_auto_send: true },
      { enabled: false, req_auto_send: true },
      { enabled: true, req_auto_send: false },
      { enabled: true, req_auto_send: null },
    ]);
    show("off");
    expect(await screen.findByText("1 row has its own setting and sends titles without asking you.")).toBeVisible();
    expect(screen.getByText(REST)).toBeVisible();

    await userEvent.click(screen.getByRole("checkbox", { name: "Titles your rows find" }));
    expect(screen.queryByText(/own setting/)).toBeNull();
    expect(screen.getByText(REST)).toBeVisible();
  });
});
