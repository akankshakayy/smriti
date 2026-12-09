/** Light / dark / follow the OS. The resolved theme is always written to
 *  <html data-theme="light|dark">, which is what the CSS keys on. The choice is
 *  saved per user on the server (PUT /auth/me/preferences) and cached in
 *  localStorage so the next page load paints in the right theme (index.html). */
export type ThemeChoice = "light" | "dark" | "system";

const STORAGE_KEY = "smriti.theme";
const DARK_QUERY = "(prefers-color-scheme: dark)";
const META_COLOR = { light: "#efe9dc", dark: "#0e1a15" } as const;

let current: ThemeChoice = "system";
let unwatch: (() => void) | undefined;

function systemPrefersDark(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia(DARK_QUERY).matches;
}

export function resolveTheme(choice: ThemeChoice): "light" | "dark" {
  if (choice === "system") return systemPrefersDark() ? "dark" : "light";
  return choice;
}

function paint(choice: ThemeChoice) {
  const resolved = resolveTheme(choice);
  document.documentElement.dataset.theme = resolved;
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", META_COLOR[resolved]);
}

export function storedTheme(): ThemeChoice {
  try {
    const value = localStorage.getItem(STORAGE_KEY);
    if (value === "light" || value === "dark" || value === "system") return value;
  } catch {
    // Storage blocked: fall back to the OS.
  }
  return "system";
}

/** Apply a choice now and keep following the OS while it is "system". */
export function applyTheme(choice: ThemeChoice): void {
  current = choice;
  try {
    localStorage.setItem(STORAGE_KEY, choice);
  } catch {
    // Not fatal: the server keeps the choice.
  }
  paint(choice);
  unwatch?.();
  unwatch = undefined;
  if (choice === "system" && typeof window.matchMedia === "function") {
    const query = window.matchMedia(DARK_QUERY);
    const onChange = () => paint(current);
    query.addEventListener?.("change", onChange);
    unwatch = () => query.removeEventListener?.("change", onChange);
  }
}

export function currentTheme(): ThemeChoice {
  return current;
}
