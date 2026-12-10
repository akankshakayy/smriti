import COMPONENTS_CSS from "./components.css?raw";
import MOTION_CSS from "./motion.css?raw";
import PAGES_CSS from "./pages.css?raw";
import THEME_CSS from "./theme.css?raw";

/** Motion limits from docs/design-guide.md (14.19): 150-250 ms, ease-out, only
 *  progress / loading / recording indicators loop, all off with reduced motion. */
const ALL = [THEME_CSS, COMPONENTS_CSS, PAGES_CSS, MOTION_CSS].join("\n");
const LOOPS_ALLOWED = ["pulse", "spin", "rec-pulse", "shimmer"]; // status, loading, recording
// The sign-in page's ambient wave (14.20): the design guide's showpiece exception, there only.
const SIGNIN_ONLY_LOOPS = ["login-wave"];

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
    for (const name of looping) expect([...LOOPS_ALLOWED, ...SIGNIN_ONLY_LOOPS]).toContain(name);
  });

  it("the sign-in page's wave loops only on the sign-in page", () => {
    for (const m of ALL.matchAll(/([^{}]+)\{[^}]*animation:\s*login-wave/g)) {
      expect(m[1].trim()).toMatch(/^\.login-wave\b/);
    }
    expect(PAGES_CSS).toMatch(/prefers-reduced-motion: reduce\)\s*\{\s*\.login-hero,\s*\.login-wave\s*\{\s*transform: none/);
  });

  it("reduced motion stops everything, loops included", () => {
    const block = MOTION_CSS.slice(MOTION_CSS.indexOf("@media (prefers-reduced-motion: reduce)"));
    expect(block).toContain("animation-duration: 0.01ms !important");
    expect(block).toContain("animation-iteration-count: 1 !important");
    expect(block).toContain("transition-duration: 0.01ms !important");
  });
});
