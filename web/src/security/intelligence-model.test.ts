import { describe, expect, it } from "vitest";
import { metadataRows } from "./Intelligence";

describe("intelligence import input", () => {
  it("does not silently accept empty or scalar metadata as a successful batch", () => {
    for (const input of ["[]", "null", "{}", '["text"]', "broken"]) expect(() => metadataRows(input)).toThrow();
    expect(metadataRows('[{"ecosystem":"npm","name":"owned-component","version":"1.0.0"}]')).toHaveLength(1);
  });
});
