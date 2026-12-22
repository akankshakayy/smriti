import { useEffect, useState } from "react";

const QUIET_MS = 400;
const LATEST_MS = 3_000;

/** False while the opened page is still loading its own data, then true for good: no
 *  request has finished for QUIET_MS, or LATEST_MS have passed. Extras that every page
 *  carries (the assistant and voice panels) load after that, so they never compete with
 *  the page itself on a slow phone (14.21 budget). */
export function useSettled(): boolean {
  const [settled, setSettled] = useState(typeof PerformanceObserver === "undefined");
  useEffect(() => {
    if (settled) return;
    const done = () => setSettled(true);
    let quiet = window.setTimeout(done, QUIET_MS * 2);
    const latest = window.setTimeout(done, LATEST_MS);
    const observer = new PerformanceObserver(() => {
      window.clearTimeout(quiet);
      quiet = window.setTimeout(done, QUIET_MS);
    });
    observer.observe({ type: "resource" });
    return () => {
      observer.disconnect();
      window.clearTimeout(quiet);
      window.clearTimeout(latest);
    };
  }, [settled]);
  return settled;
}
