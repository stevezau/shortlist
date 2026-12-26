import { expect, it } from "vitest";

import { WHY_GAVE_UP } from "@/components/dashboard/why-gave-up";

import reportService from "../../../../../shortlist/server/services/report_service.py?raw";

it("counts a watch after the same number of hours as the server", () => {
  const server = /^SETTLING_HOURS = (\d+)$/m.exec(reportService)?.[1];
  expect(server).toBeTruthy();
  expect(WHY_GAVE_UP).toContain(`counted after ${server}h`);
});
