import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { AiHandEdit } from "@/components/rows/ai/ai-hand-edit";
import type { CollectionInput, Theme } from "@/lib/types";

const AI_PICK = {
  tmdb_id: 11,
  media: "movie",
  origin: "ai",
  reason: "A heist that goes wrong",
  title: "The Long Job",
  year: 1998,
} as const;

const SAVED: Theme = {
  id: 3,
  slug: "heists",
  name: "Heists",
  emoji: null,
  brief: "",
  origin: "ai",
  media: ["movie"],
  tags: [],
  genres: [],
  excluded_genres: [],
  collections: [],
  picks: [AI_PICK, { ...AI_PICK, tmdb_id: 12, title: "Second Vault", reason: "A safecracking crew" }],
  rules: {},
  content_hash: "",
  ai_tokens: 0,
  stats: {},
};

describe("AiHandEdit", () => {
  it("keeps the AI's reason on the titles that stay when one is removed", async () => {
    const onPending = vi.fn();
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <AiHandEdit
            input={{ media: "movie" } as CollectionInput}
            saved={SAVED}
            pending={null}
            onPending={onPending}
          />
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await userEvent.click(screen.getByRole("button", { name: "Remove Second Vault" }));

    expect(onPending).toHaveBeenCalledWith(
      expect.objectContaining({ draft: expect.objectContaining({ picks: [AI_PICK] }) }),
    );
  });
});
