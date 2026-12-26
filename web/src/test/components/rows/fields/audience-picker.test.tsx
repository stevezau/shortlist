import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { AudiencePicker } from "@/components/rows/fields/audience-picker";
import { RowAudienceTable } from "@/components/rows/editor/row-audience-table";
import type { CollectionInput, User } from "@/lib/types";
import { makeUser } from "@/test/support/user-fixtures";

function user(id: number, username: string): User {
  return makeUser({ id, username, slug: username.toLowerCase(), history_depth: 10 });
}

type Audience = Pick<CollectionInput, "audience" | "audience_user_ids">;

/** The picker as the row editor mounts it: the audience table inside, sharing one selection. */
function Picker({ users, initial = { audience: "everyone", audience_user_ids: [] }, onChange = () => undefined }: {
  users: User[];
  initial?: Audience;
  onChange?: (patch: Audience) => void;
}) {
  const [value, setValue] = useState<Audience>(initial);
  const change = (next: Audience) => {
    setValue(next);
    onChange(next);
  };
  return (
    <MemoryRouter>
      <AudiencePicker audience={value.audience} audienceUserIds={value.audience_user_ids} users={users} onChange={change}>
        <RowAudienceTable
          input={value}
          users={users}
          libraries={null}
          accounts={[]}
          privacy="loading"
          onSelect={(id, checked) =>
            change({
              audience: "subset",
              audience_user_ids: checked
                ? [...value.audience_user_ids, id]
                : value.audience_user_ids.filter((selected) => selected !== id),
            })
          }
        />
      </AudiencePicker>
    </MemoryRouter>
  );
}

/** The people on the page shown: every table row but the header. */
const peopleShown = () => within(screen.getByRole("table", { name: "People" })).getAllByRole("row").slice(1);

describe("AudiencePicker", () => {
  it("keeps the people list behind a disclosure and expands on click", async () => {
    render(
      <Picker users={[user(4, "sarah"), user(5, "mike")]} initial={{ audience: "subset", audience_user_ids: [4] }} />,
    );

    // Collapsed on open: a one-line summary, individual user toggles hidden.
    const summary = screen.getByRole("button", {
      name: /1 of 2 people chosen/i,
    });
    expect(screen.queryByLabelText("sarah")).toBeNull();

    await userEvent.click(summary);
    expect(screen.getByLabelText("sarah")).toBeTruthy();
    expect(screen.getByLabelText("mike")).toBeTruthy();
  });

  it("names the Everyone / Choose people control by what it chooses", () => {
    render(<Picker users={[user(4, "sarah")]} />);
    expect(within(screen.getByRole("group", { name: "Audience" })).getByRole("button", { name: "Everyone" })).toBeVisible();
  });

  it.each([
    ["nobody is enabled", [false, false], "Nobody is enabled. Enable people on the Users page."],
    ["some are enabled", [true, false], "Everyone enabled (1 of 2). Enable more on the Users page."],
  ])("says who Everyone means when %s", (_case, enabled, said) => {
    const users = enabled.map((on, index) => ({ ...user(index + 1, `viewer${index}`), enabled: on }));
    render(<Picker users={users} />);
    expect(screen.getByText((_, element) => element?.tagName === "P" && element.textContent === said)).toBeVisible();
  });

  it("warns in the summary when nobody is chosen", () => {
    render(<Picker users={[user(4, "sarah")]} initial={{ audience: "subset", audience_user_ids: [] }} />);
    expect(screen.getByText(/Pick at least one person/i)).toBeTruthy();
  });
});

const roster = Array.from({ length: 31 }, (_, index) => ({
  ...user(index + 1, `person${String(index + 1).padStart(2, "0")}`),
  display_name: `Viewer ${String(index + 1).padStart(2, "0")}`,
  enabled: index !== 30,
}));

describe("audience search and pagination", () => {
  it("shows ten people by default in Everyone, and browsing never changes the audience", async () => {
    const onChange = vi.fn();
    render(<Picker users={roster} onChange={onChange} />);
    expect(peopleShown()).toHaveLength(10);
    expect(screen.getByRole("combobox", { name: "People per page" })).toHaveValue("10");
    expect(screen.getByRole("status")).toHaveTextContent("1-10 of 30 people");
    expect(screen.getByRole("button", { name: "Previous page" })).toBeDisabled();
    expect(screen.queryByRole("switch")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.getByRole("status")).toHaveTextContent("11-20 of 30 people");
    await userEvent.type(screen.getByRole("searchbox", { name: "Search people" }), "viewer 30");
    expect(screen.getByRole("status")).toHaveTextContent("1-1 of 1 matching people");
    expect(screen.getByText("Viewer 30")).toBeVisible();
    expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("searches usernames as well as display names, and empty results can clear the search", async () => {
    render(<Picker users={roster} />);
    const search = screen.getByRole("searchbox", { name: "Search people" });
    await userEvent.type(search, " PERSON25 ");
    expect(screen.getByText("Viewer 25")).toBeVisible();
    await userEvent.clear(search);
    await userEvent.type(search, "nobody matches");
    expect(screen.getByText("No people found")).toBeVisible();
    expect(screen.getByRole("status")).toHaveTextContent("0 matching people");
    expect(screen.getByRole("button", { name: "Previous page" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
    await userEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(search).toHaveValue("");
    expect(search).toHaveFocus();
    expect(screen.getByRole("status")).toHaveTextContent("1-10 of 30 people");
  });

  it("offers 10, 25, 50 and All, resets the page on a size change and bounds the final page", async () => {
    render(<Picker users={roster} />);
    const size = screen.getByRole("combobox", { name: "People per page" });
    expect(within(size).getAllByRole("option").map((option) => option.textContent)).toEqual(["10", "25", "50", "All"]);
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    await userEvent.selectOptions(size, "25");
    expect(screen.getByRole("status")).toHaveTextContent("1-25 of 30 people");
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.getByRole("status")).toHaveTextContent("26-30 of 30 people");
    expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
    await userEvent.selectOptions(size, "50");
    expect(peopleShown()).toHaveLength(30);
    await userEvent.selectOptions(size, "all");
    expect(screen.getByText("Page 1 of 1")).toBeVisible();
  });

  it("clamps the page when the roster shrinks", async () => {
    const onChange = vi.fn();
    const { rerender } = render(<Picker users={roster} onChange={onChange} />);
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    rerender(<Picker users={roster.slice(0, 3)} onChange={onChange} />);
    expect(screen.getByRole("status")).toHaveTextContent("1-3 of 3 people");
    expect(screen.getByText("Page 1 of 1")).toBeVisible();
    expect(onChange).not.toHaveBeenCalled();
  });

  it("preserves selections across pages, searches and an Everyone round trip", async () => {
    const onChange = vi.fn();
    render(<Picker users={roster} onChange={onChange} />);
    await userEvent.click(screen.getByRole("button", { name: "Choose people" }));
    expect(onChange).toHaveBeenLastCalledWith({ audience: "subset", audience_user_ids: [] });
    await userEvent.click(screen.getByRole("switch", { name: "Viewer 01" }));
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    await userEvent.click(screen.getByRole("switch", { name: "Viewer 11" }));
    await userEvent.type(screen.getByRole("searchbox", { name: "Search people" }), "person31");
    expect(screen.getAllByText("Shortlist disabled").length).toBeGreaterThan(0);
    await userEvent.click(screen.getByRole("switch", { name: "Viewer 31" }));
    expect(onChange).toHaveBeenLastCalledWith({ audience: "subset", audience_user_ids: [1, 11, 31] });
    await userEvent.click(screen.getByRole("button", { name: "Everyone" }));
    expect(onChange).toHaveBeenLastCalledWith({ audience: "everyone", audience_user_ids: [1, 11, 31] });
    await userEvent.click(screen.getByRole("button", { name: "Choose people" }));
    await userEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(screen.getByRole("switch", { name: "Viewer 01" })).toBeChecked();
    await userEvent.click(screen.getByRole("switch", { name: "Viewer 01" }));
    expect(onChange).toHaveBeenLastCalledWith({ audience: "subset", audience_user_ids: [11, 31] });
  });

  it("keeps selected IDs outside the current roster when one visible person is selected", async () => {
    const onChange = vi.fn();
    render(<Picker users={roster} initial={{ audience: "subset", audience_user_ids: [999] }} onChange={onChange} />);
    await userEvent.click(screen.getByRole("button", { name: /1 of 31 people chosen/ }));
    await userEvent.click(screen.getByRole("switch", { name: "Viewer 01" }));
    expect(onChange).toHaveBeenCalledWith({ audience: "subset", audience_user_ids: [999, 1] });
  });

  it("explains an empty roster without a misleading search result", () => {
    render(<Picker users={[]} />);
    expect(screen.getByText(/No users yet.*Add people/)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Clear search" })).toBeNull();
  });
});

describe("AudiencePicker whose caller says who Everyone reaches", () => {
  const quiet = (users: User[]) =>
    render(
      <AudiencePicker audience="everyone" audienceUserIds={[]} users={users} onChange={() => undefined} quietCount>
        <p>Everyone</p>
      </AudiencePicker>,
    );

  it("leaves out its own count", () => {
    quiet([user(1, "sarah")]);
    expect(screen.queryByText(/Everyone enabled/)).toBeNull();
  });

  it("still warns that nobody is enabled", () => {
    quiet([makeUser({ id: 1, username: "sarah", slug: "sarah", enabled: false })]);
    expect(screen.getByText("Nobody is enabled. Enable people on the Users page.")).toBeInTheDocument();
  });
});
