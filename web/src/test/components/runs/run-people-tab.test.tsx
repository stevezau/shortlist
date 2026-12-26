import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter, useLocation } from "react-router";
import { describe, expect, it } from "vitest";

import { RunPeopleTab } from "@/components/runs/run-people-tab";
import { groupRunByRow } from "@/lib/runs/run-rows";
import type { RunDetail, RunUserResult } from "@/lib/types";
import { makeEntry, makePick, makeRun, person as basePerson } from "@/test/support/run-fixtures";

const builtPerson = (slug: string, patch: Partial<RunUserResult> = {}) =>
  basePerson(slug, {
    breakdown: [
      makeEntry({ picks: [makePick({ title: `${slug} picked` })] }),
      makeEntry({ row_slug: "because", row_title: "Because", picks: [makePick({ title: `${slug} because` })] }),
    ],
    ...patch,
  });

const failed = (slug: string) => builtPerson(slug, { status: "error", error: "Write failed", breakdown: [] });

function Search() {
  return <output aria-label="address">{useLocation().search}</output>;
}

function show(users: RunUserResult[], at: string | string[] = "/", patch: Partial<RunDetail> = {}) {
  const history = [at].flat();
  const tab = (people: RunUserResult[]) => {
    const run = makeRun({ users: people, ...patch });
    return (
      <RunPeopleTab
        run={run}
        groups={groupRunByRow(run).groups}
        idBySlug={new Map()}
        liveLog={[]}
        notPrivate={new Set()}
      />
    );
  };
  const wrapper = ({ children }: { children: ReactNode }) => (
    <MemoryRouter initialEntries={history} initialIndex={history.length - 1}>
      {children}
      <Search />
    </MemoryRouter>
  );
  const view = render(tab(users), { wrapper });
  return { update: (people: RunUserResult[]) => view.rerender(tab(people)) };
}

const shown = () => screen.getByRole("tabpanel").getAttribute("aria-label");
const address = () => screen.getByLabelText("address").textContent;

describe("RunPeopleTab", () => {
  it("opens on the person who failed", () => {
    show([builtPerson("jess"), failed("mike")]);
    expect(shown()).toBe("mike");
  });

  it("opens on the person the address asks for", () => {
    show([builtPerson("jess"), failed("mike")], "/?user=jess");
    expect(shown()).toBe("jess");
  });

  it("ignores an unknown person in the address", () => {
    show([builtPerson("jess"), failed("mike")], "/?user=nobody");
    expect(shown()).toBe("mike");
  });

  it("keeps the person on screen when the run updates and someone else fails", () => {
    const { update } = show([builtPerson("jess"), builtPerson("mike", { status: "pending", breakdown: [] })], "/", {
      finished_at: null,
    });
    expect(shown()).toBe("jess");

    update([builtPerson("jess"), failed("mike")]);

    expect(screen.getByRole("tab", { name: /mike/ })).toBeInTheDocument();
    expect(shown()).toBe("jess");
  });

  it("writes the chosen person to the address and keeps the row on screen", async () => {
    show([builtPerson("jess"), builtPerson("mike")], "/?row=because");
    expect(screen.getByText("jess because")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: /mike/ }));

    expect(address()).toBe("?row=because&user=mike&tab=people");
    expect(screen.getByText("mike because")).toBeInTheDocument();
  });

  it("goes back over the step from the list, even after choosing someone else", async () => {
    show([builtPerson("jess"), builtPerson("mike")], "/?row=because");
    await userEvent.click(screen.getByRole("tab", { name: /mike/ }));
    await userEvent.click(screen.getByRole("tab", { name: /jess/ }));

    await userEvent.click(screen.getByRole("button", { name: "All people" }));

    expect(address()).toBe("?row=because");
  });

  it("replaces the address for someone opened by a link, rather than leaving the run", async () => {
    show([builtPerson("jess"), builtPerson("mike")], ["/?before=1", "/?tab=people&user=mike&row=because"]);

    await userEvent.click(screen.getByRole("button", { name: "All people" }));

    expect(address()).toBe("?tab=people");
  });

  it("moves focus to the person where they take the list's place", async () => {
    show([builtPerson("jess"), builtPerson("mike")]);
    const tab = screen.getByRole("tab", { name: /mike/ });
    // The column around the list, which a phone's class hides once someone is chosen.
    screen.getByRole("tablist").closest<HTMLElement>('[class*="lg:border-r"]')!.style.display = "none";

    await userEvent.click(tab);

    expect(screen.getByRole("tabpanel")).toHaveFocus();
  });

  it("moves focus back to them in the list when the list returns", async () => {
    show([builtPerson("jess"), builtPerson("mike")], "/?user=mike");
    const back = screen.getByRole("button", { name: "All people" });
    // Hidden by a phone's class once nobody is chosen.
    screen.getByRole("tabpanel").style.display = "none";

    await userEvent.click(back);

    expect(screen.getByRole("tab", { name: /mike/ })).toHaveFocus();
  });

  it("shows no list for a run of one person", () => {
    show([builtPerson("jess")]);

    expect(screen.getByText("jess picked")).toBeInTheDocument();
    expect(screen.queryByRole("tablist")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "All people" })).not.toBeInTheDocument();
  });
});
