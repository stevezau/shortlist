import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { vi } from "vitest";
import { RowEditor } from "@/components/rows/row-editor";
import type * as ApiModule from "@/lib/api";
import type { Collection, User } from "@/lib/types";
import { fullCollection } from "@/test/collection-builders";
import { BUILTINS } from "@/test/season-fixtures";
import { makeUser } from "@/test/user-fixtures";

const { updateCollection, settingsData, settingsPending, startRun, scheduleData, privacyData, effectivenessData, librariesData } = vi.hoisted(() => ({
  librariesData: { current: [] as unknown[] },
  // null = that endpoint fails, which is what every test that doesn't set one gets.
  scheduleData: { current: null as unknown },
  privacyData: { current: null as unknown },
  effectivenessData: { current: null as unknown },
  updateCollection: vi.fn((id: number, body: unknown) =>
    Promise.resolve({ ...(body as object), id }),
  ),
  startRun: vi.fn((_body: unknown) => Promise.resolve({ run_id: 42 })),
  // Mutable so a test can serve a real server's globals; empty = "settings haven't loaded".
  settingsData: { current: {} as Record<string, unknown> },
  // A settings read that never answers, so "still loading" is a state the test holds rather than hopes for.
  settingsPending: { current: false },
}));

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof ApiModule>();
  return {
    ...actual,
    api: {
      updateCollection: (id: number, body: unknown) =>
        updateCollection(id, body),
      getSettings: () => (settingsPending.current ? new Promise(() => {}) : Promise.resolve(settingsData.current)),
      getLibraries: () => Promise.resolve(librariesData.current),
      getSeasons: () => Promise.resolve(BUILTINS),
      getSeasonPresets: () => Promise.resolve([]),
      getImageProvider: () =>
        Promise.resolve({ capable: false, provider: "", reason: "" }),
      startRun: (body: unknown) => startRun(body),
      getSchedule: () =>
        scheduleData.current ? Promise.resolve(scheduleData.current) : Promise.reject(new Error("no schedule")),
      getPrivacyStatus: () =>
        privacyData.current ? Promise.resolve(privacyData.current) : Promise.reject(new Error("no privacy read")),
      getCollectionEffectiveness: () =>
        effectivenessData.current
          ? Promise.resolve(effectivenessData.current)
          : Promise.reject(new Error("no history")),
    },
  };
});

export const row = fullCollection;

export function user(patch: Partial<User> = {}): User {
  return makeUser({ history_depth: 10, ...patch });
}

export function renderEditor(collection: Collection, users: User[] = [], expand = true) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <RowEditor collection={collection} users={users} onClose={() => {}} />
      </QueryClientProvider>
    </MemoryRouter>,
  );
  if (expand) document.querySelectorAll<HTMLDetailsElement>("details[data-settings-group], details[data-setting='kind']").forEach((group) => { if (group.dataset.settingsGroup !== "Requests") group.open = true; });
}


export { updateCollection, settingsData, settingsPending, startRun, scheduleData, privacyData, effectivenessData, librariesData };
