import { describe, expect, it } from "vitest";

import { formatDate, formatDateOnly, parseUtc } from "@/lib/format";

describe("UTC timestamp handling", () => {
  it("treats zone-less timestamps as UTC", () => {
    expect(parseUtc("2026-12-09T14:00:00").toISOString()).toBe("2026-12-09T14:00:00.000Z");
  });

  it("respects an explicit Z suffix", () => {
    expect(parseUtc("2026-12-09T14:00:00Z").toISOString()).toBe("2026-12-09T14:00:00.000Z");
  });

  it("respects an explicit offset", () => {
    expect(parseUtc("2026-12-09T19:30:00+05:30").toISOString()).toBe("2026-12-09T14:00:00.000Z");
  });

  it("formats invalid or missing values as a dash", () => {
    expect(formatDate(null)).toBe("—");
    expect(formatDate("not-a-date")).toBe("—");
  });

  it("formats a date without the time for compact cards", () => {
    expect(formatDateOnly("2026-12-09T14:00:00Z")).toMatch(/Dec 9, 2026|09 Dec 2026/);
    expect(formatDateOnly(null)).toBe("—");
    expect(formatDateOnly("not-a-date")).toBe("—");
  });
});
