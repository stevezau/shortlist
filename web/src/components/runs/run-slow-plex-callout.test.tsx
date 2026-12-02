import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { RunSlowPlexCallout } from "@/components/runs/run-slow-plex-callout";
import { DOCS_SLOW_RUNS_URL } from "@/lib/support";

const ENTRY = {
  section_key: "2",
  section_title: "TV Shows",
  rating_key: "577250",
  title: "New Shows for You",
};

describe("RunSlowPlexCallout", () => {
  it("renders nothing when the key is absent", () => {
    const { container } = render(<RunSlowPlexCallout found={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("renders nothing when the list is empty", () => {
    const { container } = render(<RunSlowPlexCallout found={[]} />);
    expect(container).toBeEmptyDOMElement();
  });

  it("names each smart collection and its library", () => {
    render(
      <RunSlowPlexCallout
        found={[ENTRY, { ...ENTRY, rating_key: "9", title: "Another", section_title: "Anime" }]}
      />,
    );
    expect(screen.getByText(/Smart collections slowing this run/)).toBeInTheDocument();
    expect(screen.getByText(/“New Shows for You” in TV Shows/)).toBeInTheDocument();
    expect(screen.getByText(/“Another” in Anime/)).toBeInTheDocument();
  });

  it("speaks of one collection in the singular and several in the plural", () => {
    const { unmount } = render(<RunSlowPlexCallout found={[ENTRY]} />);
    expect(screen.getByText("A smart collection is slowing this run")).toBeInTheDocument();
    unmount();

    render(<RunSlowPlexCallout found={[ENTRY, { ...ENTRY, rating_key: "9" }]} />);
    expect(screen.getByText(/Change each one’s rule “Episode Unwatched”/)).toBeInTheDocument();
  });

  it("says what to change and links to the docs", () => {
    render(<RunSlowPlexCallout found={[ENTRY]} />);
    expect(
      screen.getByText(/Change its rule “Episode Unwatched” to “Unwatched Episodes” in Plex/),
    ).toBeInTheDocument();
    expect(screen.getByText(/“episode_unplayed” to “unplayed_episodes” in Kometa/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Why this slows runs" })).toHaveAttribute(
      "href",
      DOCS_SLOW_RUNS_URL,
    );
  });
});
