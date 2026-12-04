import { useEffect } from "react";
import { useNavigate } from "react-router-dom";

const GO: Record<string, string> = { h: "/", m: "/conversations", a: "/actions", i: "/inbox", s: "/settings" };

function typing(target: EventTarget | null): boolean {
  const el = target as HTMLElement | null;
  if (!el) return false;
  const tag = el.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || el.isContentEditable;
}

/** The app's keyboard shortcuts (lib/shortcuts.ts): "/" opens the global search, "g" then a letter
 *  goes to a page, "?" shows the list. Never while typing in a field. */
export function useShortcuts(): void {
  const navigate = useNavigate();
  useEffect(() => {
    let pendingG = 0;
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || typing(e.target)) return;
      if (e.key === "/") {
        e.preventDefault();
        window.dispatchEvent(new Event("smriti:search"));
        return;
      }
      if (e.key === "?") {
        e.preventDefault();
        navigate("/settings/help");
        return;
      }
      if (e.key === "g") {
        pendingG = Date.now();
        return;
      }
      if (pendingG && Date.now() - pendingG < 1200 && GO[e.key]) {
        e.preventDefault();
        navigate(GO[e.key]);
      }
      pendingG = 0;
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [navigate]);
}
