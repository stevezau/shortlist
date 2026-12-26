import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, within } from "@testing-library/react";
import type { ComponentProps, ReactElement } from "react";
import { createMemoryRouter, RouterProvider } from "react-router";
import { vi } from "vitest";

import { RowEditor } from "@/components/rows/editor/row-editor";

type RenderOptions = Partial<ComponentProps<typeof RowEditor>> &
  Pick<ComponentProps<typeof RowEditor>, "collection"> & {
    /** Open the folded groups, so a test can reach their controls. */
    expand?: boolean;
  };

/** The data router the editor's leave guard needs, holding one element at any address. */
export function inDataRouter(element: ReactElement) {
  return <RouterProvider router={createMemoryRouter([{ path: "*", element }])} />;
}

/**
 * The row editor with the providers it needs. A test file's own `vi.mock` of the api still applies.
 * Returns the `onClose` and `onRename` spies; a test that passes its own gets its own called instead.
 */
export function renderRowEditor({ users = [], expand = true, ...props }: RenderOptions) {
  const spies = {
    onClose: vi.fn<() => void>(),
    onRename: vi.fn<NonNullable<ComponentProps<typeof RowEditor>["onRename"]>>(),
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>{inDataRouter(<RowEditor users={users} {...spies} {...props} />)}</QueryClientProvider>,
  );
  if (expand) {
    document
      .querySelectorAll<HTMLDetailsElement>("details[data-settings-group], details[data-setting='kind']")
      .forEach((group) => {
        group.open = true;
      });
  }
  return spies;
}

/** The lines of a confirm dialog's "What this changes" list. */
export const dialogLines = (dialog: HTMLElement) =>
  within(within(dialog).getByRole("list", { name: "What this changes" }))
    .getAllByRole("listitem")
    .map((line) => line.textContent);
