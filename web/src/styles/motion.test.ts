import COMPONENTS_CSS from "./components.css?raw";
import MOTION_CSS from "./motion.css?raw";
import PAGES_CSS from "./pages.css?raw";
import THEME_CSS from "./theme.css?raw";

/** Motion limits from docs/design-guide.md (14.19): 150-250 ms, ease-out, only
 *  progress / loading / recording indicators loop, all off with reduced motion. */
const ALL = [THEME_CSS, COMPONENTS_CSS, PAGES_CSS, MOTION_CSS].join("\n");
const LOOPS_ALLOWED = ["pulse", "spin", "rec-pulse", "shimmer"]; // status, loading, recording

const ms = (value: string) => (value.endsWith("ms") ? parseFloat(value) : parseFloat(value) * 1000);

describe("motion", () => {
  it("the duration tokens stay within 150-250 ms", () => {
    for (const [, token, value] of MOTION_CSS.matchAll(/--(dur-\d):\s*([\d.]+m?s)/g)) {
      expect({ token, ok: ms(value) >= 150 && ms(value) <= 250 }).toEqual({ token, ok: true });
    }
  });

  it("no transition or one-off animation runs longer than 250 ms", () => {
    for (const [decl] of ALL.matchAll(/(?:transition|animation)(?:-duration)?:[^;]*;/g)) {
      if (decl.includes("infinite")) continue;
      for (const [value] of decl.matchAll(/(?<![\w-])\d*\.?\d+m?s\b/g)) {
        expect({ decl, ok: ms(value) <= 250 }).toEqual({ decl, ok: true });
      }
    }
  });

  it("only progress, loading and recording indicators loop", () => {
    const looping = [...ALL.matchAll(/animation:\s*([\w-]+)[^;]*infinite/g)].map((m) => m[1]);
    for (const name of looping) expect(LOOPS_ALLOWED).toContain(name);
  });

  it("reduced motion stops everything, loops included", () => {
    const block = MOTION_CSS.slice(MOTION_CSS.indexOf("@media (prefers-reduced-motion: reduce)"));
    expect(block).toContain("animation-duration: 0.01ms !important");
    expect(block).toContain("animation-iteration-count: 1 !important");
    expect(block).toContain("transition-duration: 0.01ms !important");
  });
});
