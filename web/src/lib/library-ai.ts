import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "@/lib/api";
import { queryKeys, useSettings } from "@/lib/queries";
import { useAgentStatus } from "@/lib/rows/agent";
import type { LibraryFilters, LibraryFound, LibraryRead } from "@/lib/types";

export const AI_SEARCH = "library.ai_search";

const plain = (text: string) =>
  text
    .toLocaleLowerCase()
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim()
    .replace(/^(?:the|an?) /, "");

/** Whether the quick results already answer what was typed: a title by its name, or nothing but "like" and "without". */
function answered(quick: LibraryFound, words: string): boolean {
  const typed = `${plain(words)} `;
  return quick.understood?.words === "" || quick.named.some(({ title }) => `${plain(title)} `.startsWith(typed));
}

export interface AiSearch {
  /** There is a search the quick results don't answer, and an AI to help with it. */
  helps: boolean;
  /** The owner has said their AI may read searches. Undefined until that is known. */
  on: boolean | undefined;
  reading: boolean;
  answer: LibraryRead | undefined;
  error: Error | null;
  retry: () => void;
  /** Search again without one part the AI read. */
  takeOff: (key: string) => void;
}

/** The search as the owner's AI reads it, asked once the quick results are in and don't answer it. */
export function useAiSearch(
  words: string,
  media: "movie" | "show" | null,
  { sort, ...filters }: LibraryFilters,
  /** Undefined until they are in, or when there is no search to read. */
  quick: LibraryFound | undefined,
): AiSearch {
  const available = useAgentStatus().data?.ai_ready === true;
  const settings = useSettings().data;
  const on = settings && settings[AI_SEARCH] === true;
  const [taken, setTaken] = useState<{ words: string; keys: string[] }>({ words, keys: [] });
  const gone = taken.words === words ? taken.keys : [];
  const search = JSON.stringify([words, media, filters]);
  const helps = available && words !== "" && quick !== undefined && !answered(quick, words);
  const asks = helps && on === true;
  const read = useQuery({
    queryKey: queryKeys.libraryRead(search, sort, gone),
    queryFn: () => api.readLibrarySearch({ words, media, ...filters, sort: sort ?? "best", leave_out: gone }),
    enabled: asks,
    // Each search can cost the owner money, so it is asked again only when they say so.
    staleTime: Infinity,
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    // Another order, or a part taken off, is the same reading: its titles stay until the new ones are in.
    placeholderData: (before, query) => (query?.queryKey[2] === search ? before : undefined),
  });
  return {
    helps,
    on,
    reading: asks && read.isFetching && read.data === undefined,
    answer: asks ? read.data : undefined,
    error: asks && !read.isFetching ? read.error : null,
    retry: () => void read.refetch(),
    takeOff: (key) => setTaken({ words, keys: [...gone, key] }),
  };
}
