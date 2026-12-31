import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { StepMeter } from "@/components/runs/step-meter";

const segments = (stage: string) =>
  [...render(<StepMeter stage={stage} />).container.firstElementChild!.children].map((one) =>
    one.classList.contains("bg-primary") ? "active" : one.classList.contains("bg-muted-foreground") ? "past" : "todo",
  );

describe("StepMeter", () => {
  it("stays on the write step once a row is delivered", () => {
    expect(segments("delivered")).toEqual(["past", "past", "past", "active"]);
  });

  it("has every step past once they are done", () => {
    expect(segments("done")).toEqual(["past", "past", "past", "past"]);
  });
});
