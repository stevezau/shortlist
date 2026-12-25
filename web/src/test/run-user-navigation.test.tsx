import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { UserTabs } from "@/components/runs/user-tabs";
import type { RunUserResult } from "@/lib/types";

const results = [
  { slug: "failed", username: "Failed Person", status: "error", error: "Write failed" },
  { slug: "ok", username: "Finished Person", status: "ok", error: null },
  { slug: "skipped", username: "Skipped Person", status: "skipped", error: null },
  { slug: "pending", username: "Waiting Person", status: "pending", error: null },
] as RunUserResult[];

const rowFacts = {
  panelId: "panel",
  costBySlug: new Map(),
  builtBySlug: new Map(),
  newBySlug: new Map(),
  notPrivate: new Set<string>(),
};

describe("Run person navigation", () => {
  it("describes the non-error filter honestly, including waiting and skipped people", async () => {
    render(<UserTabs {...rowFacts} results={results} selected="ok" onSelect={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: "No errors 3" }));
    expect(screen.queryByRole("tab", { name: /Failed Person/ })).not.toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Waiting Person/ })).toBeVisible();
    expect(screen.getByRole("tab", { name: /Skipped Person/ })).toBeVisible();
  });
  it("moves through people with the vertical arrow keys and Home/End", () => {
    const select = vi.fn();
    render(<UserTabs {...rowFacts} results={results} selected="failed" onSelect={select} />);
    const failed = screen.getByRole("tab", { name: /Failed Person/ });
    failed.focus(); fireEvent.keyDown(failed, { key: "ArrowDown" });
    expect(screen.getByRole("tab", { name: /Finished Person/ })).toHaveFocus();
    expect(select).toHaveBeenLastCalledWith("ok");
    fireEvent.keyDown(document.activeElement!, { key: "End" });
    expect(screen.getByRole("tab", { name: /Waiting Person/ })).toHaveFocus();
    fireEvent.keyDown(document.activeElement!, { key: "Home" });
    expect(failed).toHaveFocus();
  });

  const tabStops = () => screen.getAllByRole("tab").filter((tab) => tab.tabIndex === 0);

  it("is one Tab stop, on the selected person", () => {
    render(<UserTabs {...rowFacts} results={results} selected="ok" onSelect={vi.fn()} />);
    expect(tabStops()).toEqual([screen.getByRole("tab", { name: /Finished Person/ })]);
  });

  it("stays reachable when a filter hides the selected person", async () => {
    render(<UserTabs {...rowFacts} results={results} selected="failed" onSelect={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: "No errors 3" }));
    expect(tabStops()).toEqual([screen.getAllByRole("tab")[0]]);
  });

  it("keeps the filter and search outside the list of tabs", () => {
    const many = Array.from({ length: 12 }, (_, i) => ({ ...results[i % 4]!, slug: `p${i}`, username: `Person ${i}` }));
    render(<UserTabs {...rowFacts} results={many} selected="p0" onSelect={vi.fn()} />);
    const list = screen.getByRole("tablist");
    expect(within(list).queryByRole("searchbox")).not.toBeInTheDocument();
    expect(within(list).queryByRole("button")).not.toBeInTheDocument();
    expect(screen.getByRole("searchbox", { name: "Search people in this run" })).toBeInTheDocument();
  });

  const people = (count: number) =>
    Array.from({ length: count }, (_, i) => ({
      ...results[1]!,
      slug: `p${i}`,
      username: `account${i}`,
      display_name: `Person ${i}`,
    }));

  it("finds a person by the name shown, not only their username", async () => {
    render(<UserTabs {...rowFacts} results={people(11)} selected="p0" onSelect={vi.fn()} />);
    const search = screen.getByRole("searchbox", { name: "Search people in this run" });

    await userEvent.type(search, "Person 7");
    expect(screen.getAllByRole("tab")).toHaveLength(1);
    expect(screen.getByRole("tab", { name: /Person 7/ })).toBeVisible();

    await userEvent.clear(search);
    await userEvent.type(search, "account3");
    expect(screen.getByRole("tab", { name: /Person 3/ })).toBeVisible();
    expect(screen.getAllByRole("tab")).toHaveLength(1);

    await userEvent.clear(search);
    await userEvent.type(search, "nobody");
    expect(screen.queryAllByRole("tab")).toHaveLength(0);
    expect(screen.getByText("No one matches “nobody”.")).toBeInTheDocument();
  });

  it("offers no search for ten people or fewer", () => {
    render(<UserTabs {...rowFacts} results={people(10)} selected="p0" onSelect={vi.fn()} />);
    expect(screen.getAllByRole("tab")).toHaveLength(10);
    expect(screen.queryByRole("searchbox")).toBeNull();
  });
});
