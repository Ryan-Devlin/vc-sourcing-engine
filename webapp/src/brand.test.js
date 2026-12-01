import { describe, expect, it } from "vitest";
import { accentShades, DEFAULT_BRANDING, monogram, pageTitle } from "./brand";

describe("workspace branding", () => {
  it("is neutral by default", () => {
    expect(DEFAULT_BRANDING.product_name).toBe("Sourcing Intelligence");
    expect(DEFAULT_BRANDING.logo_url).toBe("");
    expect(JSON.stringify(DEFAULT_BRANDING).toLowerCase()).not.toContain("glasswing");
  });

  it("derives every accent variable from one colour", () => {
    const shades = accentShades("#0f766e");
    expect(shades["--brand"]).toBe("rgb(15, 118, 110)");
    expect(Object.keys(shades)).toEqual(["--brand", "--brand-strong", "--brand-tint", "--brand-line", "--brand-shadow"]);
  });

  it("falls back to the default accent on invalid input", () => {
    expect(accentShades("red")).toEqual(accentShades(DEFAULT_BRANDING.accent));
    expect(accentShades("javascript:alert(1)")["--brand"]).toBe(accentShades(DEFAULT_BRANDING.accent)["--brand"]);
  });

  it("builds a monogram and title from the firm name", () => {
    expect(monogram({ firm_name: "Alpha Partners" })).toBe("AP");
    expect(monogram({ product_name: "Sourcing Intelligence" })).toBe("SI");
    expect(pageTitle({ firm_name: "Alpha Partners" })).toBe("Sourcing Intelligence · Alpha Partners");
    expect(pageTitle({})).toBe("Sourcing Intelligence");
  });
});
