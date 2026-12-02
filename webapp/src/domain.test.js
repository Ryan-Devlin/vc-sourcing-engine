import { describe, expect, it } from "vitest";
import {
  daysAgoLabel, dealAgeLabel, easternDateKey, formatCount, formatEasternDate, formatEasternDateTime, pageCount,
  plainSnippet,
} from "./domain";

describe("table display helpers", () => {
  it("formats counts and page totals", () => {
    expect(formatCount(41308)).toMatch(/41.308|41,308/);
    expect(pageCount(41308, 100)).toBe(414);
    expect(pageCount(0, 100)).toBe(1);
  });

  it("renders crawler highlights as plain safe text", () => {
    expect(plainSnippet("A <mark>robotics</mark> company")).toBe(
      "A robotics company",
    );
  });

  it("formats deal age from its first classification time", () => {
    const now = new Date("2026-08-10T20:00:00Z");
    expect(dealAgeLabel("2026-08-10T02:00:00Z", now)).toBe("Today");
    expect(dealAgeLabel("2026-08-09T01:00:00Z", now)).toBe("1 day old");
    expect(dealAgeLabel("2026-08-01T20:00:00Z", now)).toBe("9 days old");
    expect(dealAgeLabel("", now)).toBe("Age unknown");
  });
});

describe("Eastern time display", () => {
  it("shows instants on the New York calendar, whatever the viewer's zone", () => {
    // 9:30pm Eastern on Dec 2 is already Dec 3 in UTC.
    expect(easternDateKey("2026-12-03T02:30:00Z")).toBe("2026-12-02");
    expect(formatEasternDate("2026-12-03T02:30:00Z")).toBe("Dec 2, 2026");
    expect(formatEasternDateTime("2026-12-03T02:30:00Z")).toMatch(/^Dec 2, 2026,? 9:30\sPM ET$/);
    expect(formatEasternDateTime("2026-07-01T03:30:00Z")).toMatch(/^Jun 30, 2026,? 11:30\sPM ET$/);
  });

  it("treats a timestamp without a zone as the server's UTC", () => {
    expect(formatEasternDateTime("2026-12-03 02:30:00")).toMatch(/^Dec 2, 2026,? 9:30\sPM ET$/);
  });

  it("never shifts a bare calendar date", () => {
    expect(formatEasternDate("2026-11-30")).toBe("Nov 30, 2026");
    expect(formatEasternDate("2019")).toBe("Jan 1, 2019");
    expect(formatEasternDate("")).toBe("—");
  });

  it("counts calendar days in Eastern time", () => {
    const morning = new Date("2026-12-03T14:00:00Z"); // 9am Eastern, Dec 3
    expect(daysAgoLabel("2026-12-03T04:30:00Z", morning)).toBe("Yesterday"); // 11:30pm Eastern, Dec 2
    expect(daysAgoLabel("2026-12-03T05:30:00Z", morning)).toBe("Today");
    expect(daysAgoLabel("2026-11-30T15:00:00Z", morning)).toBe("3 days ago");
  });
});
