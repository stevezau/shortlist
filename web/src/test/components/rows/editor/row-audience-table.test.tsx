import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { MemoryRouter } from "react-router";
import { describe, expect, it, vi } from "vitest";

import { AudiencePicker } from "@/components/rows/fields/audience-picker";
import { RowAudienceTable } from "@/components/rows/editor/row-audience-table";
import { makeUser } from "@/test/support/user-fixtures";
import type { AccountPrivacy, CollectionInput, PrivacyStatus, User } from "@/lib/types";

const users: User[] = Array.from({ length: 35 }, (_, index) => makeUser({
  id: index + 1, username: `person${String(index + 1).padStart(2, "0")}`, display_name: `Viewer ${index + 1}`,
  slug: `person${index + 1}`, user_type: index === 32 ? "owner" : "shared", enabled: index !== 33,
  prefs: index === 34 ? { paused: true } : {}, history_depth: 10, plex_account_id: index + 1,
}));

describe("the actual audience table", () => {
  it("pages the reached people in Everyone and keeps the real library/privacy columns", async () => {
    render(<MemoryRouter><RowAudienceTable input={{ audience: "everyone", audience_user_ids: [] }} users={users} libraries={null} accounts={[]} privacy="error" /></MemoryRouter>);
    const table = screen.getByRole("table", { name: "People" });
    expect(within(table).getAllByRole("row")).toHaveLength(11);
    expect(screen.getByRole("status")).toHaveTextContent("1-10 of 32 people");
    expect(within(table).getByRole("columnheader", { name: "Gets a copy in" })).toBeInTheDocument();
    expect(within(table).getAllByText("Not checked")).toHaveLength(10);
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    expect(screen.getByRole("status")).toHaveTextContent("11-20 of 32 people");
    await userEvent.type(screen.getByRole("searchbox", { name: "Search people" }), "person32");
    expect(within(table).getAllByRole("row")).toHaveLength(2);
    expect(screen.getByRole("status")).toHaveTextContent("1-1 of 1 matching people");
    expect(screen.getByText(/Plex can.t restrict the owner/)).toBeVisible();
  });

  it("combines selection and the real table into one searchable roster without dropping disabled users", async () => {
    const onChange = vi.fn();
    function EditorAudience() {
      const [input, setInput] = useState<Pick<CollectionInput, "audience" | "audience_user_ids">>({ audience: "everyone", audience_user_ids: [] });
      return <AudiencePicker audience={input.audience} audienceUserIds={input.audience_user_ids} users={users} onChange={setInput}>
        <RowAudienceTable input={input} users={users} libraries={null} accounts={[]} privacy="loading" onSelect={(id, checked) => {
          const next = { audience: "subset" as const, audience_user_ids: checked ? [...input.audience_user_ids, id] : input.audience_user_ids.filter((value) => value !== id) };
          setInput(next);
          onChange(next);
        }} />
      </AudiencePicker>;
    }
    render(<MemoryRouter><EditorAudience /></MemoryRouter>);
    await userEvent.click(screen.getByRole("button", { name: "Choose people" }));
    expect(screen.getAllByRole("searchbox")).toHaveLength(1);
    expect(screen.getAllByRole("table")).toHaveLength(1);
    await userEvent.click(screen.getByRole("switch", { name: "Viewer 1" }));
    await userEvent.click(screen.getByRole("button", { name: "Next page" }));
    await userEvent.click(screen.getByRole("switch", { name: "Viewer 11" }));
    await userEvent.type(screen.getByRole("searchbox", { name: "Search people" }), "person34");
    expect(screen.getAllByText("Shortlist disabled").length).toBeGreaterThan(0);
    await userEvent.click(screen.getByRole("switch", { name: "Viewer 34" }));
    expect(onChange).toHaveBeenLastCalledWith({ audience: "subset", audience_user_ids: [1, 11, 34] });
    await userEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect(screen.getByRole("switch", { name: "Viewer 1" })).toBeChecked();
  });
});

describe("whether a person's account hides other rows", () => {
  const person = users[0]!;
  const account = (state: string, patch: Partial<AccountPrivacy> = {}) =>
    ({ user_id: person.id, state, restriction_profile: "", ...patch }) as AccountPrivacy;

  function renderFor(found: AccountPrivacy) {
    render(
      <MemoryRouter>
        <RowAudienceTable input={{ audience: "everyone", audience_user_ids: [] }} users={[person]} libraries={null} accounts={[found]} privacy="ready" />
      </MemoryRouter>,
    );
    return screen.getByRole("table", { name: "People" });
  }

  it.each([
    ["hiding", account("hiding"), "Yes", false],
    ["a missing share filter", account("missing"), "No: share filter missing", true],
    ["a filter Plex can't read", account("unreadable_filter"), "No: Plex can't read its share filter", true],
    ["a restriction profile", account("refused_by_plex", { restriction_profile: "teen" }), "No: teen restriction profile", true],
    ["an account left alone", account("left_alone"), "No: left alone by choice", false],
    ["an unknown state", account("unknown"), "Not checked", false],
  ] as const)("answers for %s", (_name, found, text, links) => {
    const table = renderFor(found);

    expect(within(table).getByText((_, node) => node?.textContent === (links ? `${text} →` : text))).toBeInTheDocument();
    expect(within(table).queryByRole("link") !== null).toBe(links);
    if (links) expect(within(table).getByRole("link")).toHaveAttribute("href", "/privacy");
  });

  it("names the account type in words", () => {
    const table = renderFor(account("hiding"));

    expect(within(table).getByText("Shared")).toBeInTheDocument();
    expect(within(table).queryByText("shared")).not.toBeInTheDocument();
  });
});

describe("the audience table and a filter Plex is not applying", () => {
  it("never answers Yes for an account a run saw other people's rows through", () => {
    const account: AccountPrivacy = {
      account_id: 1, user_id: 1, user: "person01", display_name: "Viewer 1", slug: "person1", user_type: "shared",
      state: "hiding", hides: ["shortlist_person2"], missing: [], should_hide: ["shortlist_person2"],
      other_conditions: [], restriction_profile: "", manage_sharing: true,
    };
    const status = {
      accounts: [account],
      rows_on_plex: ["shortlist_person2"],
      enforcement: { measured: true, not_enforced: { person01: ["1"] } },
    } as unknown as PrivacyStatus;
    render(<MemoryRouter><RowAudienceTable input={{ audience: "everyone", audience_user_ids: [] }} users={users.slice(0, 1)} libraries={null} accounts={[account]} status={status} privacy="ready" /></MemoryRouter>);

    expect(screen.getByRole("link", { name: /No: rules stored, not applied/ })).toBeInTheDocument();
    expect(screen.queryByText("Yes")).toBeNull();
  });
});

describe("a trailer row's audience table", () => {
  it("says an account with a restriction profile doesn't get the row", () => {
    const child = makeUser({ id: 1, display_name: "Kit", restriction_profile: "older_kid", enabled: true, prefs: {} });
    render(
      <MemoryRouter>
        <RowAudienceTable input={{ audience: "everyone", audience_user_ids: [], trailer_row: true }} users={[child]} libraries={null} accounts={[]} privacy="ready" />
      </MemoryRouter>,
    );
    expect(screen.getByText("Doesn't get this row")).toBeInTheDocument();
  });
});
