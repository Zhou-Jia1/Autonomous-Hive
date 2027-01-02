import { describe, expect, it } from "vitest";
import { commercialTabs, objectInput, verificationSamples } from "./commercial-model";

describe("security commercial input boundaries", () => {
  it("only accepts JSON objects for signed manifests and offline samples", () => {
    expect(objectInput('{"self_owned":true}')).toEqual({ self_owned: true });
    for (const value of ["null", "[]", "12", "broken"]) expect(() => objectInput(value)).toThrow();
  });
  it("offers empty local samples rather than generated attack results", () => {
    expect(Object.keys(verificationSamples)).toHaveLength(6);
    expect(verificationSamples["access.comparison"].observations).toEqual([]);
    expect(verificationSamples["payment.hmac"].secret).toBe("");
    expect(commercialTabs.map(([key]) => key)).toContain("governance");
  });
});
