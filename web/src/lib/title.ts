import { useEffect } from "react";

export const APP_NAME = "Smriti";

/** The browser tab title for a page (14.18): "Meeting · Weekly ops sync – Smriti".
 *  Parts that are empty (e.g. a meeting title still loading) are left out. */
export function pageTitle(...parts: (string | null | undefined)[]): string {
  const shown = parts.map((p) => p?.trim()).filter(Boolean);
  return shown.length ? `${shown.join(" · ")} – ${APP_NAME}` : APP_NAME;
}

export function usePageTitle(...parts: (string | null | undefined)[]): void {
  const title = pageTitle(...parts);
  useEffect(() => {
    document.title = title;
  }, [title]);
}
