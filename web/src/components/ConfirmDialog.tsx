import { Loader2 } from "lucide-react";
import { type ReactNode, useState } from "react";

import { ErrorAlert, Modal } from "./ui";

/** Asks before anything destructive (14.13, 14.14): says what will happen, and the
 *  confirm button names the action. Escape or Cancel leaves everything as it was. */
export function ConfirmDialog({
  title,
  message,
  confirmLabel,
  danger = true,
  onConfirm,
  onClose,
}: {
  title: string;
  message: string;
  confirmLabel: string;
  danger?: boolean;
  onConfirm: () => Promise<void> | void;
  onClose: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  async function confirm() {
    setBusy(true);
    setError(undefined);
    try {
      await onConfirm();
      onClose();
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <Modal title={title} onClose={onClose}>
      <p style={{ marginTop: 0 }}>{message}</p>
      <ErrorAlert error={error} />
      <div className="row" style={{ justifyContent: "flex-end", gap: 10, flexWrap: "wrap" }}>
        <button type="button" className="btn" onClick={onClose} disabled={busy} autoFocus>
          Cancel
        </button>
        <button type="button" className={`btn ${danger ? "btn-danger" : "btn-primary"}`} onClick={() => void confirm()} disabled={busy}>
          {busy && <Loader2 size={15} className="spin" />} {confirmLabel}
        </button>
      </div>
    </Modal>
  );
}

type Ask = { title: string; message: string; confirmLabel: string; danger?: boolean; onConfirm: () => Promise<void> | void };

/** `const [dialog, ask] = useConfirm()`: render `dialog`, call `ask({...})` before a
 *  destructive action; it runs only after the person confirms. */
export function useConfirm(): [ReactNode, (ask: Ask) => void] {
  const [pending, setPending] = useState<Ask>();
  const dialog = pending ? <ConfirmDialog {...pending} onClose={() => setPending(undefined)} /> : null;
  return [dialog, setPending];
}
