import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, expect, vi } from "vitest";
import { RowEditor } from "@/components/rows/row-editor";
import type * as ApiModule from "@/lib/api";
import { type RowTemplate } from "@/lib/row-templates";
import type { Collection, CollectionInput } from "@/lib/types";
import { BUILTINS, preview } from "@/test/season-fixtures";

// Mutable so a test can serve the owner's own seasons beside the built-ins.
const catalogueData = vi.hoisted(() => ({
  current: [] as unknown[],
  load: null as (() => Promise<unknown[]>) | null,
}));
const seasonCalls = vi.hoisted(() => ({ presets: [] as unknown[], create: vi.fn() }));

const { updateCollection, createCollection, settingsData, librariesData, rowSources } = vi.hoisted(() => ({
  updateCollection: vi.fn((id: number, body: unknown) =>
    Promise.resolve({ ...(body as object), id }),
  ),
  createCollection: vi.fn((body: unknown) =>
    Promise.resolve({ ...(body as object), id: 99 }),
  ),
  // Mutable so a test can serve a real server's globals; empty = the server's defaults.
  settingsData: { current: {} as Record<string, unknown> },
  // Mutable so a test can offer libraries to narrow a row to; empty = none listed.
  librariesData: { current: [] as { key: string; title: string; type: string }[] },
  // What the Your requests block's sources panel reads: one connected Overseerr, nothing else.
  rowSources: {
    overseerr: "connected",
    radarr: "off",
    sonarr: "off",
    complete: true,
    problems: [],
    seerr_requests: 3,
    seerr_requesters: 2,
    seerr_linked: 2,
    servers: [],
    tagged_movies: 0,
    tagged_shows: 0,
    people: [],
    tags: [],
  },
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      updateCollection: (id: number, body: unknown) => updateCollection(id, body),
      createCollection: (body: unknown) => createCollection(body),
      getSettings: () => Promise.resolve(settingsData.current),
      getLibraries: () => Promise.resolve(librariesData.current),
      getLibraryCollections: () => Promise.resolve([]),
      getSeasons: () => catalogueData.load?.() ?? Promise.resolve(catalogueData.current),
      getSeasonPresets: () => Promise.resolve(seasonCalls.presets),
      createSeason: (body: unknown) => seasonCalls.create(body),
      previewSeason: () => Promise.resolve(preview()),
      getImageProvider: () => Promise.resolve({ capable: false, provider: "", reason: "" }),
      getRequestRowSources: () => Promise.resolve(rowSources),
      startRun: () => Promise.resolve({ run_id: 1 }),
    },
  };
});

export function renderEditor(collection: Collection | null, template: RowTemplate | null = null) {
  const onClose = vi.fn();
  const onRename = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <RowEditor collection={collection} template={template} users={[]} onClose={onClose} onRename={onRename} />
      </QueryClientProvider>
    </MemoryRouter>,
  );
  document.querySelectorAll<HTMLDetailsElement>("details[data-settings-group], details[data-setting='kind']").forEach((group) => { group.open = true; });
  return { onClose, onRename };
}

export const renderedSettings = () =>
  [...document.querySelectorAll("[data-setting]")].map((el) => el.getAttribute("data-setting")).sort();

export const save = () => userEvent.click(screen.getByRole("button", { name: /Save changes|Add row/ }));

export const kindRadio = (name: string) =>
  within(screen.getByRole("radiogroup", { name: "What kind of row is this?" })).getByRole("radio", {
    name,
  });

export const buildRadio = (name: "Per person" | "Shared") =>
  within(screen.getByRole("radiogroup", { name: "Row scope" })).getByRole("radio", { name });

/** Picks a kind on a saved row and confirms the dialog, taking whatever name it proposes. */
export async function switchTo(kind: string) {
  const confirm = async () => {
    const dialog = await screen.findByRole("dialog");
    await userEvent.click(within(dialog).getByRole("button", { name: "Change it" }));
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  };
  if (kind !== "Seasonal") {
    const mode = buildRadio(kind === "Popular on this server" ? "Shared" : "Per person");
    if (!(mode as HTMLInputElement).checked) {
      await userEvent.click(mode);
      await confirm();
    }
  }
  if (!(kindRadio(kind) as HTMLInputElement).checked) {
    await userEvent.click(kindRadio(kind));
    await confirm();
  }
}

export const savedBody = async () => {
  await save();
  await waitFor(() => expect(updateCollection).toHaveBeenCalledTimes(1));
  return updateCollection.mock.calls[0]?.[1] as CollectionInput;
};

beforeEach(() => {
  updateCollection.mockClear();
  createCollection.mockClear();
  settingsData.current = {};
  librariesData.current = [];
  catalogueData.current = BUILTINS;
  catalogueData.load = null;
  seasonCalls.presets = [];
  seasonCalls.create.mockReset();
});


export { catalogueData, seasonCalls, updateCollection, createCollection, settingsData, librariesData, rowSources };
