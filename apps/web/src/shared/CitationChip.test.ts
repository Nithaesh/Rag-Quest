import { describe, expect, it } from "vitest";
import { parseCitations } from "./CitationChip";

describe("parseCitations", () => {
  it("parses all five source citation formats", () => {
    const sample = [
      "Budget rose [DOC: Q3_Marketing_Budget.pdf#p2]",
      "and invoices hit [SQL: invoices:INV-9001]",
      "while errors spiked [LOG: cloud_acl_audit.json:14]",
      "flagged in [EMAIL: msg-8841]",
      "and discussed on [SLACK: finance-1731200000].",
    ].join(" ");

    const parsed = parseCitations(sample);
    expect(parsed).toHaveLength(5);
    expect(parsed.map((c) => c.sourceType)).toEqual([
      "DOC",
      "SQL",
      "LOG",
      "EMAIL",
      "SLACK",
    ]);
    expect(parsed[0].reference).toBe("Q3_Marketing_Budget.pdf#p2");
    expect(parsed[1].reference).toBe("invoices:INV-9001");
    expect(parsed[2].reference).toBe("cloud_acl_audit.json:14");
    expect(parsed[3].reference).toBe("msg-8841");
    expect(parsed[4].reference).toBe("finance-1731200000");
  });

  it("ignores non-matching brackets", () => {
    const parsed = parseCitations("Plain [note] and [UNKNOWN: foo:1]");
    expect(parsed).toEqual([]);
  });
});
