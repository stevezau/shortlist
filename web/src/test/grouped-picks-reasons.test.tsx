import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";

import { GroupedPicks } from "@/components/user-detail/grouped-picks";
import type { Pick } from "@/lib/types";

it.each([
  ["a title already watched", { sources: ["history"] }, "Worth another watch"],
  ["a title they requested", { sources: ["requests"] }, "They asked for these"],
  ["a title from their watchlist", { sources: ["watchlist"] }, "On their watchlist"],
])("gives the reason under %s", (_, patch, reason) => {
  // A seed title as well: these three reasons win over "Because you watched …".
  const pick = { rank: 1, rating_key: 0, title: "Arrival", seed_title: "Dune", ...patch } as unknown as Pick;
  render(<GroupedPicks picks={[pick]} collapseAfter={10} />);

  expect(screen.getByText(reason)).toBeInTheDocument();
});
