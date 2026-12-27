import { useMutation } from "@tanstack/react-query";

import { api, ApiError, apiErrorMessage } from "@/lib/api";
import { DEFAULT_ROW_SLUG } from "@/lib/constants";
import { useRefreshRowsAndSettings } from "@/lib/queries";
import { blankInput, OVER_TIME_DEFAULTS, toInput } from "@/lib/rows/collections";
import { rowKindOf } from "@/lib/rows/row-kinds";
import { maxSeedsSeed } from "@/lib/rows/row-globals";
import { findRowTemplate } from "@/lib/rows/row-templates";
import type { Collection, CollectionBody } from "@/lib/types";

/** The rows offered beside Picked for You, each a row template's id. */
export type StarterId = "because-you-watched" | "popular-here" | "seasonal";

export const STARTER_ROWS: readonly { id: StarterId; title: string; hint: string }[] = [
  {
    id: "because-you-watched",
    title: "Because you watched",
    hint: "Films like the last one each person watched.",
  },
  {
    id: "popular-here",
    title: "Popular on this server",
    hint: "One row for everyone, from what several people watched.",
  },
  {
    id: "seasonal",
    title: "Seasonal",
    hint: "Films for Valentine’s Day, Halloween and Christmas, hidden in between.",
  },
];

export const STARTER_IDS: StarterId[] = STARTER_ROWS.map((row) => row.id);

/** Whether the server already has a row of each starter's type, judged by what the row does, not its name. */
const HAS: Record<StarterId, (row: Collection, globalMaxSeeds: number) => boolean> = {
  "because-you-watched": (row, globalMaxSeeds) =>
    row.slug !== DEFAULT_ROW_SLUG && kindOf(row, globalMaxSeeds) === "byw",
  "popular-here": (row, globalMaxSeeds) =>
    kindOf(row, globalMaxSeeds) === "popular" && !row.theme_id && row.theme_mode !== "agent" && !row.ends_at,
  seasonal: (row) => row.seasons.length > 0,
};

/** The default row is never asked about by name, so the name Settings gives it isn't needed. */
function kindOf(row: Collection, globalMaxSeeds: number) {
  return rowKindOf(toInput(row), { isDefault: false, globalMaxSeeds, defaultRowName: "" }).kind;
}

export function missingStarters(rows: Collection[], globalMaxSeeds: number): StarterId[] {
  return STARTER_IDS.filter((id) => !rows.some((row) => HAS[id](row, globalMaxSeeds)));
}

function starterBody(id: StarterId, schedule: string | undefined): CollectionBody {
  return {
    ...blankInput(),
    ...findRowTemplate(id)?.values,
    ...OVER_TIME_DEFAULTS,
    theme_id: null,
    hub_anchor: {},
    ...(schedule === undefined ? {} : { schedule }),
  };
}

/**
 * Adds the chosen starter rows the server doesn't have, one at a time. A failure names its row and keeps
 * the ones before it, and trying again adds only what is still missing.
 */
export function useAddStarterRows() {
  const refresh = useRefreshRowsAndSettings();
  return useMutation({
    mutationFn: async ({ ids, schedule }: { ids: StarterId[]; schedule?: string }) => {
      const [rows, settings] = await Promise.all([api.listCollections(), api.getSettings()]);
      const missing = missingStarters(rows, maxSeedsSeed(settings));
      for (const row of STARTER_ROWS.filter(({ id }) => ids.includes(id) && missing.includes(id))) {
        try {
          await api.createCollection(starterBody(row.id, schedule));
        } catch (error) {
          throw new ApiError(
            error instanceof ApiError ? error.status : 0,
            `Couldn’t add “${row.title}”. ${apiErrorMessage(error, "Try again.")}`,
          );
        }
      }
    },
    onSettled: refresh,
  });
}
