import { describe, expect, it } from "vitest";

import snapshot from "../../openapi.snapshot.json";
import { ACTION_CHUNK } from "@/lib/request-batches";

describe("ACTION_CHUNK", () => {
  it("equals the most ids the server takes in one inbox action", () => {
    const { RequestAction } = snapshot.components.schemas;
    expect(RequestAction.properties.ids.maxItems).toBe(ACTION_CHUNK);
  });
});
