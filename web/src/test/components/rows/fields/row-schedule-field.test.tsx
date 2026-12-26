import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { RowScheduleField } from "@/components/rows/fields/row-schedule-field";

function renderField() {
  const onChange = vi.fn();
  render(<RowScheduleField value="0 6 * * *" onChange={onChange} />);
  return { onChange, time: screen.getByLabelText("Run at") };
}

describe("RowScheduleField — a cleared Run at box", () => {
  it("leaves the schedule alone, rather than moving the row to half past midnight", () => {
    const { onChange, time } = renderField();

    fireEvent.change(time, { target: { value: "" } });

    expect(onChange).not.toHaveBeenCalled();
    expect(time).toHaveValue("");
  });

  it("puts the last time back when the box is left", () => {
    const { time } = renderField();
    fireEvent.change(time, { target: { value: "" } });

    fireEvent.blur(time);

    expect(time).toHaveValue("06:00");
  });

  it("keeps the last time when the cadence changes while the box is empty", async () => {
    const { onChange, time } = renderField();
    fireEvent.change(time, { target: { value: "" } });

    await userEvent.click(screen.getByRole("button", { name: "Weekly" }));

    expect(onChange).toHaveBeenLastCalledWith("0 6 * * 0");
  });

  it("takes a newly typed time", () => {
    const { onChange, time } = renderField();
    fireEvent.change(time, { target: { value: "" } });

    fireEvent.change(time, { target: { value: "07:45" } });

    expect(onChange).toHaveBeenLastCalledWith("45 7 * * *");
    expect(time).toHaveValue("07:45");
  });
});
