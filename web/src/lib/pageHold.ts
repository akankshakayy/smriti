/** Keeps the page open while a recording runs (plan 12.11).
 *
 *  Loaded by main.tsx before the router: the browser tells listeners about the back button
 *  in the order they were added, and only the first can keep it from the router. */

let onBack: ((e: PopStateEvent) => void) | undefined;
window.addEventListener("popstate", (e) => onBack?.(e), true);

/**
 * While recording, a link, a tab of the meeting page or the back button would close the
 * recorder. They are held back and `onHeld` tells the person why. Opening in a new
 * browser tab still works. Returns the function that ends the guard.
 */
export function holdPage(onHeld: () => void): () => void {
  const url = window.location.href;
  const state: unknown = window.history.state;
  const click = (e: MouseEvent) => {
    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    const target = e.target instanceof Element ? e.target.closest("a[href], [role=tab]") : null;
    if (!target) return;
    if (target instanceof HTMLAnchorElement) {
      const leaves = target.origin === window.location.origin && !target.getAttribute("href")!.startsWith("#");
      if (!leaves || target.target === "_blank" || target.hasAttribute("download")) return;
    }
    e.preventDefault();
    e.stopImmediatePropagation();
    onHeld();
  };
  onBack = (e: PopStateEvent) => {
    e.stopImmediatePropagation(); // before the router sees it
    window.history.pushState(state, "", url);
    onHeld();
  };
  window.addEventListener("click", click, true);
  return () => {
    window.removeEventListener("click", click, true);
    onBack = undefined;
  };
}
