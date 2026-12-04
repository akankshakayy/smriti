/** Short confirmations of what just happened (14.14): `toast("Saved.")`. Shown by
 *  <Toaster /> in the layout for a few seconds, announced to screen readers. */
export type Toast = { id: number; text: string; tone: "ok" | "error" };

type Listener = (toast: Toast) => void;
const listeners = new Set<Listener>();
let next = 1;

export function toast(text: string, tone: Toast["tone"] = "ok"): void {
  const item = { id: next++, text, tone };
  listeners.forEach((l) => l(item));
}

export function onToast(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
