import type { CollectionInput } from "@/lib/types";

/** Where a trailer row's titles come from, as the editor and its save bar name it. */
export const TITLES_FROM_LABELS: Record<CollectionInput["titles_from"], string> = {
  rows: "Titles your rows found",
  ai: "Titles AI finds",
  both: "Both",
};
