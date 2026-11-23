import { Check, Pencil, X } from "lucide-react";
import { useState, type ReactNode } from "react";

interface Props {
  /** What is edited, for labels ("transcript line at 0:12"). */
  label: string;
  /** The text shown in the box; `load` replaces it when editing starts (e.g. unredacted). */
  initial: string;
  load?: () => Promise<string>;
  onSave: (text: string) => Promise<void>;
  canEdit: boolean;
  children: ReactNode;
}

/** Correct a piece of text in place (plan 14.3): a pencil for people with edit
 *  rights, then a box with Save / Cancel. Clicks and keys inside stay inside, so a
 *  playable transcript line doesn't start playing while it is edited. */
export function InlineEdit({ label, initial, load, onSave, canEdit, children }: Props) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  async function start(event: React.MouseEvent) {
    event.stopPropagation();
    setError(undefined);
    setText(initial);
    setEditing(true);
    if (load) {
      try {
        setText(await load());
      } catch (err) {
        setError((err as Error).message);
      }
    }
  }

  async function save() {
    setBusy(true);
    setError(undefined);
    try {
      await onSave(text.trim());
      setEditing(false);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (!editing) {
    return (
      <span className="inline-edit">
        {children}
        {canEdit && (
          <button type="button" className="btn btn-icon btn-sm btn-ghost inline-edit-btn" onClick={start}
                  aria-label={`Edit ${label}`} title="Correct this">
            <Pencil size={13} />
          </button>
        )}
      </span>
    );
  }
  return (
    <div className="inline-editor" onClick={(e) => e.stopPropagation()} onKeyDown={(e) => {
      e.stopPropagation();
      if (e.key === "Escape") setEditing(false);
    }}>
      <textarea className="input" aria-label={label} value={text} rows={Math.min(6, Math.max(2, Math.ceil(text.length / 70)))}
                onChange={(e) => setText(e.target.value)} autoFocus />
      <div className="row" style={{ gap: 6, marginTop: 6 }}>
        <button type="button" className="btn btn-sm btn-primary" onClick={save} disabled={busy || !text.trim()}>
          <Check size={14} /> Save
        </button>
        <button type="button" className="btn btn-sm btn-ghost" onClick={() => setEditing(false)} disabled={busy}>
          <X size={14} /> Cancel
        </button>
        {error && <span className="faint" role="alert">{error}</span>}
      </div>
    </div>
  );
}
