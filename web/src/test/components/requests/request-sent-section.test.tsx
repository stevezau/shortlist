import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { SentSection } from "@/components/requests/request-sections";
import { displayNameLookup } from "@/lib/people/user-names";

const idle = { isError: false, isPending: false, mutate: () => {} } as never;

function renderSent(viaSeerr: boolean) {
  render(
    <SentSection
      items={[]}
      total={3}
      filtered
      onClearAll={() => {}}
      viaSeerr={viaSeerr}
      radarrUrl=""
      sonarrUrl=""
      overseerrUrl=""
      clear={idle}
      again={idle}
      busy={false}
      arrView={() => ({}) as never}
      nameOf={displayNameLookup([])}
    />,
  );
}

describe("SentSection's Clear all tooltip", () => {
  it.each([
    [true, "The titles stay in Overseerr and"],
    [false, "The titles stay in Radarr or Sonarr and"],
  ])("names the app requests go through (Overseerr: %s)", (viaSeerr, words) => {
    renderSent(viaSeerr);

    expect(screen.getByRole("button", { name: "Clear all (3)" })).toHaveAttribute("title", expect.stringContaining(words));
  });
});
