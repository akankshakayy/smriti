import { useEffect, useState } from "react";

import * as api from "../api/endpoints";

/** How often an open app asks whether a new version was deployed (14.17). */
export const VERSION_CHECK_MS = 3 * 60_000;

/** This app's build, from <meta name="smriti-build"> written by the web build
 *  (vite.config.ts); null in development and tests, where no check is made. */
export function runningBuild(): string | null {
  return document.querySelector('meta[name="smriti-build"]')?.getAttribute("content") || null;
}

/** True once the server serves a different web build than the one running here (an
 *  app left open across a deploy keeps its old code until reloaded). Checked at start,
 *  every few minutes and whenever the window regains focus; errors are ignored. */
export function useNewVersion(): boolean {
  const [stale, setStale] = useState(false);
  useEffect(() => {
    const mine = runningBuild();
    if (!mine || stale) return;
    let active = true;
    const check = () => {
      api.getAbout().then(
        (about) => {
          if (active && about.web_build && about.web_build !== mine) setStale(true);
        },
        () => undefined,
      );
    };
    const onVisible = () => {
      if (document.visibilityState === "visible") check();
    };
    check();
    const timer = window.setInterval(check, VERSION_CHECK_MS);
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      active = false;
      window.clearInterval(timer);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [stale]);
  return stale;
}
