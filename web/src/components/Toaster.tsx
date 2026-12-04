import { CheckCircle2, CircleAlert, X } from "lucide-react";
import { useEffect, useState } from "react";

import { onToast, type Toast } from "../lib/toast";

const SHOW_MS = 4000;

/** Renders toasts (lib/toast.ts): bottom of the screen, a few seconds each, polite live region. */
export function Toaster() {
  const [items, setItems] = useState<Toast[]>([]);
  useEffect(
    () =>
      onToast((t) => {
        setItems((all) => [...all.slice(-2), t]);
        window.setTimeout(() => setItems((all) => all.filter((x) => x.id !== t.id)), SHOW_MS);
      }),
    [],
  );
  return (
    <div className="toaster" aria-live="polite" aria-label="Messages">
      {items.map((t) => (
        <div key={t.id} className={`toast toast-${t.tone}`}>
          {t.tone === "ok" ? <CheckCircle2 size={18} aria-hidden /> : <CircleAlert size={18} aria-hidden />}
          <span>{t.text}</span>
          <button type="button" className="toast-close" aria-label="Dismiss" onClick={() => setItems((all) => all.filter((x) => x.id !== t.id))}>
            <X size={15} />
          </button>
        </div>
      ))}
    </div>
  );
}
