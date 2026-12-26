import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type * as ApiModule from "@/lib/api";
import { StepTmdb } from "@/pages/setup/step-tmdb";
import { renderWithProviders, testClient } from "@/test/support/render-app";

const { getSettings, putSettings, testConnection } = vi.hoisted(() => ({
  getSettings: vi.fn(),
  putSettings: vi.fn((_values: Record<string, unknown>) => Promise.resolve({})),
  testConnection: vi.fn((_service: string) =>
    Promise.resolve({ ok: true, message: "Connected" }),
  ),
}));

vi.mock("@/lib/api", async (importOriginal) => ({
  ...(await importOriginal<typeof ApiModule>()),
  api: {
    getSettings: () => getSettings(),
    putSettings: (values: Record<string, unknown>) => putSettings(values),
    testConnection: (service: string) => testConnection(service),
  },
}));

const SAVED = {
  "tautulli.url": "http://taut:8181",
  "tautulli.apikey": "•••••", // secrets come back redacted from GET /api/settings
  "tmdb.apikey": "•••••",
};

function renderStep(
  data: Record<string, unknown> = {},
  update: (patch: Record<string, unknown>) => void = vi.fn(),
) {
  renderWithProviders(<StepTmdb data={data} update={update} next={vi.fn()} complete={vi.fn()} />);
}

describe("StepTmdb settings persistence", () => {
  beforeEach(() => {
    getSettings.mockReset();
    putSettings.mockClear();
  });

  it("seeds the fields from saved settings so they survive Back/Next (key shown masked)", async () => {
    getSettings.mockResolvedValue(SAVED);
    renderStep();
    await screen.findByDisplayValue("http://taut:8181"); // wait for the async seed to land
    expect(screen.getByLabelText("Tautulli URL")).toHaveValue(
      "http://taut:8181",
    );
    expect(screen.getByLabelText("Tautulli API key")).toHaveValue("•••••");
    expect(
      screen.getByLabelText("TMDB API key"),
    ).toHaveValue("•••••");
  });

  it("does not clobber typing when nothing is saved yet", async () => {
    getSettings.mockResolvedValue({});
    renderStep();
    const key = await screen.findByLabelText("Tautulli API key");
    expect(key).toHaveValue("");
    await userEvent.type(key, "mysecret");
    expect(key).toHaveValue("mysecret");
  });

  it("clears the TMDB works-flag when the tested key is invalid, so Next stays blocked", async () => {
    getSettings.mockResolvedValue({});
    testConnection.mockResolvedValueOnce({
      ok: false,
      message: "TMDB rejected the key",
    });
    const update = vi.fn();
    renderStep({}, update);
    await userEvent.type(
      await screen.findByLabelText(
        "TMDB API key",
      ),
      "wrong-key",
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Test key" }),
    );
    await waitFor(() =>
      expect(update).toHaveBeenCalledWith({ tmdb_set: false }),
    );
  });

  it("un-verifies a previously-valid TMDB key the moment it's edited", async () => {
    getSettings.mockResolvedValue({});
    const update = vi.fn();
    renderStep({ tmdb_set: true }, update); // already validated on a prior visit
    await userEvent.type(
      await screen.findByLabelText(
        "TMDB API key",
      ),
      "x",
    );
    expect(update).toHaveBeenCalledWith({ tmdb_set: false });
  });

  it("re-sends the redacted mask unchanged on save (backend treats it as no-change)", async () => {
    getSettings.mockResolvedValue(SAVED);
    renderStep();
    await screen.findByDisplayValue("http://taut:8181"); // wait for the seed to land
    await userEvent.click(screen.getByRole("button", { name: "Save & test" }));
    await waitFor(() =>
      expect(putSettings).toHaveBeenCalledWith({
        "tautulli.url": "http://taut:8181",
        "tautulli.apikey": "•••••",
      }),
    );
  });
});

describe("StepTmdb Tautulli connection", () => {
  beforeEach(() => {
    getSettings.mockReset();
    getSettings.mockResolvedValue(SAVED);
  });

  function renderStateful() {
    function Wizard() {
      const [data, setData] = useState<Record<string, unknown>>({ history_source: "tautulli" });
      return (
        <StepTmdb
          data={data}
          update={(patch) => setData((current) => ({ ...current, ...patch }))}
          next={vi.fn()}
          complete={vi.fn()}
        />
      );
    }
    renderWithProviders(<Wizard />);
  }

  it("drops the Connected badge when a re-test fails, and keeps the section open", async () => {
    testConnection.mockResolvedValueOnce({ ok: false, message: "Tautulli rejected the key" });
    renderStateful();
    await screen.findByDisplayValue("http://taut:8181");
    expect(screen.getByText("Connected")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Save & test" }));

    expect(await screen.findByText("Tautulli rejected the key")).toBeInTheDocument();
    expect(screen.queryByText("Connected")).not.toBeInTheDocument();
    expect(screen.getByLabelText("Tautulli URL").closest("details")).toHaveAttribute("open");
  });

  it.each(["Tautulli URL", "Tautulli API key"])("drops the Connected badge once the %s is edited", async (field) => {
    renderStateful();
    await screen.findByDisplayValue("http://taut:8181");

    await userEvent.type(screen.getByLabelText(field), "x");

    expect(screen.queryByText("Connected")).not.toBeInTheDocument();
    expect(screen.getByLabelText(field).closest("details")).toHaveAttribute("open");
  });
});

describe("StepTmdb Back and Next", () => {
  it("shows what was just saved when the step is opened again", async () => {
    const store: Record<string, unknown> = {};
    getSettings.mockReset().mockImplementation(() => Promise.resolve({ ...store }));
    putSettings.mockImplementationOnce((values) => {
      Object.assign(store, values);
      return Promise.resolve({});
    });
    const client = testClient();
    const step = <StepTmdb data={{}} update={vi.fn()} next={vi.fn()} complete={vi.fn()} />;

    const first = renderWithProviders(step, { client });
    await waitFor(() => expect(getSettings).toHaveBeenCalled());
    await userEvent.type(await screen.findByLabelText("TMDB API key"), "abc123");
    await userEvent.click(screen.getByRole("button", { name: "Test key" }));
    await waitFor(() => expect(testConnection).toHaveBeenCalled());
    first.unmount();
    renderWithProviders(step, { client });

    expect(await screen.findByDisplayValue("abc123")).toBeInTheDocument();
  });
});

describe("StepTmdb TMDB walkthrough", () => {
  it("links to TMDB signup and offers no Tautulli skip button", async () => {
    getSettings.mockResolvedValue({});
    renderStep();
    const link = await screen.findByRole("link", { name: /themoviedb\.org\/signup/ });
    expect(link).toHaveAttribute("href", "https://www.themoviedb.org/signup");
    expect(screen.getByText(/Read Access Token will not work/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Skip/ })).not.toBeInTheDocument();
  });
});
