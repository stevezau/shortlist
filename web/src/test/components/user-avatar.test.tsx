import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { UserAvatar } from "@/components/user-avatar";

describe("UserAvatar initials", () => {
  it("takes initials from the name's words, not from bracketed notes or punctuation", () => {
    // Plex display names carry notes: "Alex - Sam's Mate (P)" rendered "A(", and "Kara (Sam/Jo
    // Friend) (P)" rendered "K(" — a bracket where a letter belongs.
    render(<UserAvatar name="Alex - Sam's Mate (P)" labelled />);
    expect(screen.getByRole("img", { name: "Alex - Sam's Mate (P)" })).toHaveTextContent(/^AM$/);
  });

  it("uses a name that is only a first name plus notes as one word", () => {
    render(<UserAvatar name="Kara (Sam/Jo Friend) (P)" labelled />);
    expect(screen.getByRole("img", { name: "Kara (Sam/Jo Friend) (P)" })).toHaveTextContent(/^KA$/);
  });

  it("keeps a one-word name's first two letters", () => {
    render(<UserAvatar name="guest" labelled />);
    expect(screen.getByRole("img", { name: "guest" })).toHaveTextContent(/^GU$/);
  });

  it("falls back to a question mark for a name with no letters at all", () => {
    render(<UserAvatar name="(!)" labelled />);
    expect(screen.getByRole("img", { name: "(!)" })).toHaveTextContent(/^\?$/);
  });
});

describe("UserAvatar picture", () => {
  const picture = (container: HTMLElement) => container.querySelector("img");

  it("shows only initials, and asks for nothing, without a user id", () => {
    const { container } = render(<UserAvatar name="Kara" />);
    expect(picture(container)).toBeNull();
    expect(container).toHaveTextContent("KA");
  });

  it("keeps the picture invisible until it has loaded", () => {
    const { container } = render(<UserAvatar name="Kara" userId={7} />);
    const img = picture(container)!;
    expect(img).toHaveAttribute("src", expect.stringMatching(/\/api\/users\/7\/avatar$/));
    expect(img).toHaveClass("opacity-0");

    fireEvent.load(img);

    expect(img).not.toHaveClass("opacity-0");
  });

  it("keeps the initials when there is no picture to load", () => {
    const { container } = render(<UserAvatar name="Kara" userId={7} labelled />);

    fireEvent.error(picture(container)!);

    expect(picture(container)).toBeNull();
    expect(screen.getByRole("img", { name: "Kara" })).toHaveTextContent("KA");
  });

  it("starts again when it is handed another person", () => {
    const { container, rerender } = render(<UserAvatar name="Kara" userId={7} />);
    fireEvent.load(picture(container)!);

    rerender(<UserAvatar name="Sam" userId={8} />);

    expect(picture(container)).toHaveAttribute("src", expect.stringMatching(/\/api\/users\/8\/avatar$/));
    expect(picture(container)).toHaveClass("opacity-0");
  });
});
