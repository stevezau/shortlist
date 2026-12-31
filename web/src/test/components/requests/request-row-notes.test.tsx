import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { PendingRow } from "@/components/requests/request-parts";
import { displayNameLookup } from "@/lib/people/user-names";
import type { ArrView } from "@/lib/requests/requests";
import type { RequestCandidate } from "@/lib/types";

const ITEM: RequestCandidate = {
  id: 1,
  tmdb_id: 100,
  media_type: "movie",
  title: "Dune: Part Two",
  year: 2024,
  imdb_id: "",
  language: "",
  poster_path: "",
  overview: "",
  rating: 8.3,
  vote_count: 5000,
  demand: 4,
  tags: [],
  wanters: [],
  why: [],
  status: "pending",
  detail: "",
  held_by: "",
  waiting_reason: "",
  sent_via: null,
  excluded: false,
  arr_slug: null,
  updated_at: null,
};

function renderRow(arrView: ArrView, item: RequestCandidate = ITEM, nameOf = displayNameLookup([])) {
  render(
    <MemoryRouter>
      <PendingRow
        item={item}
        suggested={false}
        viaSeerr={false}
        checked={false}
        onToggle={vi.fn()}
        globalTag=""
        preferredLanguages={[]}
        languageModeOn={false}
        disabled={false}
        arrView={arrView}
        nameOf={nameOf}
        onSend={vi.fn()}
        onDelete={vi.fn()}
        onReject={vi.fn()}
        busy={false}
        sending={false}
      />
    </MemoryRouter>,
  );
}

describe("what a waiting title says about Radarr", () => {
  it("says only that it is already there, since Request again moves sent titles back here", () => {
    renderRow({ kind: "status", status: "searching" });

    expect(screen.getByText("Already in Radarr.")).toBeInTheDocument();
  });

  it("sends the owner to Connections, where the address and key are", async () => {
    renderRow({ kind: "unreachable", app: "Radarr" });

    await userEvent.click(screen.getByRole("button", { name: /why/i }));

    expect(await screen.findByText(/URL and API key are right in Settings → Connections/)).toBeInTheDocument();
  });
});

describe("why a title is here", () => {
  it("fills {user} with the name their rows show, beside the name the owner calls them", async () => {
    const people = [{ username: "quinn_88", display_name: "Quinn H", called: { rows: { name: "Quinny" } } }];
    const why = [{ user: "quinn_88", row: "{user}'s picks", source: "", seed: "" }] as RequestCandidate["why"];
    renderRow({ kind: "status", status: "searching" }, { ...ITEM, why }, displayNameLookup(people));

    await userEvent.click(screen.getByRole("button", { name: /details/i }));

    expect(screen.getByText("Quinny's picks")).toBeInTheDocument();
    expect(screen.getByText("Quinn H")).toBeInTheDocument();
  });
});
