import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { PersonList } from "@/components/runs/person-list";
import type { RunLogEntry, RunUserResult } from "@/lib/types";
import { makeEntry, person } from "@/test/support/run-fixtures";

// Listed as failed, then done by name, then skipped.
const results = [
  person("sarah", { breakdown: [makeEntry({ added: ["Heat", "Dune"] })] }),
  person("mike", { status: "error", error: "Write failed" }),
  person("jess", { status: "skipped" }),
];

function show(users: RunUserResult[], selected: string, live?: Map<string, RunLogEntry>, notPrivate: string[] = []) {
  const onSelect = vi.fn();
  const list = (people: RunUserResult[], started = live) => (
    <PersonList
      users={people}
      live={started}
      notPrivate={new Set(notPrivate)}
      selected={selected}
      onSelect={onSelect}
      panelId="panel"
    />
  );
  const view = render(list(users));
  return { onSelect, update: (people: RunUserResult[]) => view.rerender(list(people)) };
}

const tab = (name: RegExp) => screen.getByRole("tab", { name });
const tabStops = () => screen.getAllByRole("tab").filter((one) => one.tabIndex === 0);
const many = Array.from({ length: 11 }, (_, i) =>
  person(`p${i}`, { username: `account${i}`, display_name: `Person ${i}` }),
);

describe("PersonList", () => {
  afterEach(() => vi.useRealTimers());

  it("moves through people with Up, Down, Home and End, wrapping", () => {
    const { onSelect } = show(results, "mike");
    tab(/mike/).focus();

    fireEvent.keyDown(tab(/mike/), { key: "ArrowDown" });
    expect(tab(/sarah/)).toHaveFocus();
    expect(onSelect).toHaveBeenLastCalledWith("sarah");
    fireEvent.keyDown(tab(/sarah/), { key: "End" });
    expect(tab(/jess/)).toHaveFocus();
    fireEvent.keyDown(tab(/jess/), { key: "ArrowDown" });
    expect(tab(/mike/)).toHaveFocus();
    fireEvent.keyDown(tab(/mike/), { key: "ArrowUp" });
    expect(tab(/jess/)).toHaveFocus();
    fireEvent.keyDown(tab(/jess/), { key: "Home" });
    expect(tab(/mike/)).toHaveFocus();
  });

  it.each<[string, string, number]>([
    ["beside the list", "block", 1],
    ["off the screen", "none", 0],
  ])("with the person's panel %s, an arrow key moves focus and selects accordingly", (_, display, calls) => {
    const panel = document.body.appendChild(document.createElement("div"));
    panel.id = "panel";
    panel.style.display = display;
    const { onSelect } = show(results, "mike");
    tab(/mike/).focus();

    fireEvent.keyDown(tab(/mike/), { key: "ArrowDown" });

    expect(tab(/sarah/)).toHaveFocus();
    expect(onSelect).toHaveBeenCalledTimes(calls);
    panel.remove();
  });

  it("keeps the same button, and the focus on it, when someone moves to another heading", () => {
    const { update } = show([person("sarah", { status: "pending" }), person("mike")], "sarah", new Map());
    const button = tab(/sarah/);
    button.focus();

    update([person("sarah"), person("mike")]);

    expect(screen.queryByText("Waiting")).not.toBeInTheDocument();
    expect(tab(/sarah/)).toBe(button);
    expect(button).toHaveFocus();
  });

  it("is one Tab stop, on the selected person", () => {
    show(results, "sarah");
    expect(tabStops()).toEqual([tab(/sarah/)]);
    expect(tab(/sarah/)).toHaveAttribute("aria-selected", "true");
    expect(tab(/sarah/)).toHaveAttribute("aria-controls", "panel");
  });

  it("stays reachable when a search hides the selected person", async () => {
    show(many, "p0");
    await userEvent.type(screen.getByRole("searchbox", { name: "Find a person in this run" }), "Person 7");

    expect(tabStops()).toEqual([tab(/Person 7/)]);
  });

  it("finds a person by the name shown or their username", async () => {
    show(many, "p0");
    const search = screen.getByRole("searchbox", { name: "Find a person in this run" });

    expect(within(screen.getByRole("tablist")).queryByRole("searchbox")).not.toBeInTheDocument();
    await userEvent.type(search, "Person 7");
    expect(screen.getAllByRole("tab")).toEqual([tab(/Person 7/)]);
    await userEvent.clear(search);
    await userEvent.type(search, "account3");
    expect(screen.getAllByRole("tab")).toEqual([tab(/Person 3/)]);
    await userEvent.clear(search);
    await userEvent.type(search, "nobody");
    expect(screen.queryByRole("tab")).not.toBeInTheDocument();
    expect(screen.getByText("No one matches “nobody”.")).toBeInTheDocument();
  });

  it("offers no search for ten people or fewer", () => {
    show(many.slice(0, 10), "p0");
    expect(screen.getAllByRole("tab")).toHaveLength(10);
    expect(screen.queryByRole("searchbox")).not.toBeInTheDocument();
  });

  it("shows what each person got, and who is not private", () => {
    show(results, "mike", undefined, ["jess"]);

    expect(tab(/sarah/)).toHaveTextContent("2 new");
    expect(tab(/sarah/)).not.toHaveTextContent("not private");
    expect(tab(/jess/)).toHaveTextContent("not private");
  });

  it("shows the stage a working person is at, and no stage for one still waiting", () => {
    show(
      [person("sarah", { status: "pending" }), person("mike", { status: "pending" })],
      "sarah",
      new Map([["sarah", { stage: "curating", counts: {} } as RunLogEntry]]),
    );

    expect(tab(/sarah/)).toHaveTextContent("Choosing titles");
    expect(tab(/mike/)).toHaveTextContent(/^mike$/);
  });

  it.each<[number, string]>([
    [22_000, "22s"],
    [108_000, "1m 48s"],
    [400, ""],
  ])("times the step of someone being worked on in whole seconds, %ims in", (ago, timer) => {
    vi.useFakeTimers({ now: new Date("2026-08-18T04:20:00Z") });
    const started = (user: string) =>
      [user, { user, stage: "curating", counts: {}, ts: new Date(Date.now() - ago).toISOString() }] as const;
    const live = new Map([started("sarah"), started("mike")] as unknown as [string, RunLogEntry][]);
    // Mike is done: he has a log line, and no timer.
    show([person("sarah", { status: "pending" }), person("mike")], "sarah", live);

    expect(tab(/sarah/).textContent).toBe(`sarahChoosing titles${timer}`);
    expect(tab(/mike/).textContent).toBe("mike");
  });
});
