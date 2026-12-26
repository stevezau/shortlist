import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";

/**
 * Press Save in the row editor. The bar only shows with something to save, so a test of what an
 * untouched field sends types one character of description first.
 */
export async function saveRow(): Promise<void> {
  if (!screen.queryByRole("button", { name: /Save changes|Add row/ })) {
    await userEvent.type(screen.getByLabelText("Description"), "x");
  }
  await userEvent.click(screen.getByRole("button", { name: /Save changes|Add row/ }));
}
