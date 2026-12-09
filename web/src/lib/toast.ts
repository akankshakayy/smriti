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

/** A failure, always said (14.18: never silent): "Couldn't save: <the server's reason>". */
export function toastError(err: unknown, what = "That didn't work"): void {
  const reason = err instanceof Error ? err.message : typeof err === "string" ? err : "";
  toast(reason ? `${what}: ${reason}` : `${what}.`, "error");
}
