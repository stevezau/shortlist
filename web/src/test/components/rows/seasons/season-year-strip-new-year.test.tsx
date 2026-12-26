import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { SeasonYearStrip } from "@/components/rows/seasons/season-year-strip";

import { CHRISTMAS } from "@/test/support/season-fixtures";

describe("SeasonYearStrip across New Year", () => {
  it("draws a window that crosses it at both ends of the strip", () => {
    render(<SeasonYearStrip seasons={[CHRISTMAS]} leadDays={30} afterDays={10} today="2026-10-02" />);

    const bars = screen.getAllByTitle(/^Christmas: /);
    expect(bars).toHaveLength(2);
    const [december, january] = bars;
    expect(january).toHaveStyle({ left: "0%" });
    expect(parseFloat(december!.style.left)).toBeGreaterThan(85);
    expect(parseFloat(december!.style.left) + parseFloat(december!.style.width)).toBeCloseTo(100, 5);
  });
});
