// Workspace branding: product name, firm name, logo and accent colour.
// The platform carries no firm's identity by default; each workspace sets
// its own in Settings → Branding (validated server-side).

export const DEFAULT_BRANDING = {
  product_name: "Sourcing Intelligence",
  firm_name: "",
  logo_url: "",
  accent: "#3448c5",
};

function hexToRgb(hex) {
  const value = /^#([0-9a-f]{6})$/i.exec(hex || "");
  if (!value) return null;
  const n = parseInt(value[1], 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

function mix([r, g, b], [r2, g2, b2], amount) {
  const m = (a, c) => Math.round(a + (c - a) * amount);
  return `rgb(${m(r, r2)}, ${m(g, g2)}, ${m(b, b2)})`;
}

/** The five accent variables derived from one hex colour. Invalid input
 *  falls back to the neutral default rather than producing broken CSS. */
export function accentShades(hex) {
  const rgb = hexToRgb(hex) || hexToRgb(DEFAULT_BRANDING.accent);
  return {
    "--brand": `rgb(${rgb.join(", ")})`,
    "--brand-strong": mix(rgb, [0, 0, 0], 0.22),
    "--brand-tint": mix(rgb, [255, 255, 255], 0.93),
    "--brand-line": mix(rgb, [255, 255, 255], 0.72),
    "--brand-shadow": `rgba(${rgb.join(", ")}, .22)`,
  };
}

export function pageTitle(branding) {
  const b = { ...DEFAULT_BRANDING, ...(branding || {}) };
  return b.firm_name ? `${b.product_name} · ${b.firm_name}` : b.product_name;
}

/** Apply a branding object to the document: CSS accent variables + title. */
export function applyBranding(branding) {
  const b = { ...DEFAULT_BRANDING, ...(branding || {}) };
  const shades = accentShades(b.accent);
  const root = document.documentElement.style;
  for (const [name, value] of Object.entries(shades)) root.setProperty(name, value);
  document.title = pageTitle(b);
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute("content", shades["--brand"]);
  return b;
}

/** Initials for the generated mark when a workspace has no logo. */
export function monogram(branding) {
  const source = (branding?.firm_name || branding?.product_name || "SI").trim();
  const words = source.split(/\s+/).filter(Boolean);
  return (words.length > 1 ? words[0][0] + words[1][0] : source.slice(0, 2)).toUpperCase();
}
