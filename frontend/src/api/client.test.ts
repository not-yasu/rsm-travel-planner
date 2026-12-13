import { describe, expect, it } from "vitest";

import { formatMoney } from "./client";

describe("formatMoney", () => {
  it("shows decimal strings exactly, never through floating point", () => {
    expect(formatMoney({ amount: "1234567.10", currency: "USD" })).toBe("$1,234,567.10");
    expect(formatMoney({ amount: "0.30", currency: "USD" })).toBe("$0.30");
    expect(formatMoney({ amount: "-15.5", currency: "USD" })).toBe("-$15.50");
    expect(formatMoney(null)).toBe("—");
  });
});
