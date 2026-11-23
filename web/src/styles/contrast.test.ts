import COMPONENTS_CSS from "./components.css?raw";
import PAGES_CSS from "./pages.css?raw";
import THEME_CSS from "./theme.css?raw";

/** WCAG 2.1 contrast of the colour tokens, in both themes. Text pairs need AA
 *  (4.5:1); the accent used only for icons and outlines needs 3:1. */
const SHEETS: Record<string, string> = {
  "theme.css": THEME_CSS,
  "components.css": COMPONENTS_CSS,
  "pages.css": PAGES_CSS,
};
const read = (name: string) => SHEETS[name];
const THEME = THEME_CSS;

function tokens(block: string): Record<string, string> {
  const out: Record<string, string> = {};
  for (const m of block.matchAll(/--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6}|rgba\([^)]*\))/g)) out[m[1]] = m[2];
  return out;
}

function block(selector: string): string {
  const start = THEME.indexOf(`${selector} {`);
  expect(start).toBeGreaterThanOrEqual(0);
  return THEME.slice(start, THEME.indexOf("\n}", start));
}

const LIGHT = tokens(block(":root"));
const DARK = { ...LIGHT, ...tokens(block(':root[data-theme="dark"]')) };
const THEMES = { light: LIGHT, dark: DARK };

type Rgb = [number, number, number];

function parse(value: string, over?: Rgb): Rgb {
  if (value.startsWith("#")) return [1, 3, 5].map((i) => parseInt(value.slice(i, i + 2), 16)) as Rgb;
  const [r, g, b, a] = value.slice(5, -1).split(",").map(Number);
  const base = over ?? [255, 255, 255];
  return [r, g, b].map((c, i) => c * a + base[i] * (1 - a)) as Rgb;
}

function luminance([r, g, b]: Rgb): number {
  const lin = (c: number) => ((c /= 255) <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

function ratio(a: Rgb, b: Rgb): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const SURFACES = ["surface", "surface-raised", "surface-sunken", "bg-1", "bg-2", "bg-3"];
const TINTS = ["violet-soft", "sky-soft", "sun-soft", "mint-soft", "coral-soft"];
const TEXT = ["text", "text-muted", "text-faint", "accent-text", "mint-text", "sun-text", "sky-text", "danger-text"];

describe.each(Object.entries(THEMES))("%s theme", (_name, t) => {
  it.each(TEXT)("--%s is readable (4.5:1) on every surface and tint", (fg) => {
    for (const bg of [...SURFACES, ...TINTS]) {
      expect({ fg, bg, ratio: ratio(parse(t[fg]), parse(t[bg])) >= 4.5 }).toEqual({ fg, bg, ratio: true });
    }
  });

  it("highlighted search words stay readable", () => {
    for (const bg of SURFACES) {
      const mark = parse(t["mark-bg"], parse(t[bg]));
      expect(ratio(parse(t.text), mark)).toBeGreaterThanOrEqual(4.5);
    }
  });

  it("the accent colour for icons and focus rings is visible (3:1)", () => {
    for (const bg of SURFACES) expect(ratio(parse(t.violet), parse(t[bg]))).toBeGreaterThanOrEqual(3);
  });
});

it("white button text is readable on every stop of the primary and coral (danger) gradients", () => {
  const css = read("components.css");
  const white: Rgb = [255, 255, 255];
  for (const cls of [".btn-primary", ".btn-coral"]) {
    const rule = css.slice(css.indexOf(`${cls} {`), css.indexOf("}", css.indexOf(`${cls} {`)));
    const stops = [...rule.matchAll(/#[0-9a-fA-F]{6}|var\(--([a-z-]+)\)/g)]
      .map((m) => (m[1] ? LIGHT[m[1]] : m[0]))
      .filter((v) => v?.startsWith("#") && v.toLowerCase() !== "#ffffff");
    expect(stops.length).toBeGreaterThan(0);
    for (const stop of stops) expect(ratio(white, parse(stop))).toBeGreaterThanOrEqual(4.5);
  }
});

it("no stylesheet still keys dark mode on the media query alone", () => {
  for (const name of ["theme.css", "components.css", "pages.css"]) {
    expect(read(name)).not.toMatch(/prefers-color-scheme/);
  }
});
