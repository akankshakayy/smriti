import { AlertCircle, X } from "lucide-react";
import { useEffect, type ReactNode } from "react";

import type { PipelineStatus } from "../lib/status";
import { inProgress, STATUS_LABEL, STATUS_TONE } from "../lib/status";

export function Backdrop() {
  return (
    <div className="backdrop" aria-hidden="true">
      <span />
      <span />
      <span />
    </div>
  );
}

export function Logo({ size = 48 }: { size?: number }) {
  return (
    <div className="orb orb-brand" style={{ width: size, height: size, borderRadius: size * 0.38 }} aria-hidden="true">
      <svg width={size * 0.52} height={size * 0.52} viewBox="0 0 24 24" fill="none">
        <path
          d="M4 14c2-5 4-5 6 0s4 5 6 0 3-4 4-2"
          stroke="currentColor"
          strokeWidth="2.6"
          strokeLinecap="round"
          strokeLinejoin="round"
        />
        <circle cx="12" cy="6" r="1.8" fill="var(--vermillion)" />
      </svg>
    </div>
  );
}

export function StatusPill({ status }: { status: PipelineStatus }) {
  return (
    <span className={`pill ${STATUS_TONE[status]}`}>
      {inProgress(status) && <span className="dot-pulse" />}
      {STATUS_LABEL[status]}
    </span>
  );
}

export function ErrorAlert({ error }: { error: Error | string | undefined }) {
  if (!error) return null;
  return (
    <div className="alert" role="alert">
      <AlertCircle size={18} style={{ flex: "none", marginTop: 2 }} />
      <span>{typeof error === "string" ? error : error.message}</span>
    </div>
  );
}

/** A loading skeleton (14.14): grey bars in the shape of what is coming, with the
 *  label for screen readers. `lines` sets how many bars. */
export function Loading({ label = "Loading", lines = 3 }: { label?: string; lines?: number }) {
  return (
    <div className="skeleton" aria-busy="true">
      <span className="sr-only">{label}…</span>
      {Array.from({ length: lines }, (_, i) => (
        <span key={i} className="skeleton-bar" aria-hidden style={{ width: `${[92, 76, 84, 60, 70][i % 5]}%` }} />
      ))}
    </div>
  );
}

export function Empty({
  icon,
  art,
  tone = "",
  title,
  children,
}: {
  icon?: ReactNode;
  /** An illustration (components/Art.tsx) in place of the icon. */
  art?: ReactNode;
  tone?: string;
  title: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty">
      {art ?? <div className={`orb ${tone}`}>{icon}</div>}
      <h3>{title}</h3>
      {children && <div className="muted" style={{ maxWidth: 420, fontWeight: 650 }}>{children}</div>}
    </div>
  );
}

export function Modal({
  title,
  onClose,
  children,
  wide = false,
}: {
  title: string;
  onClose: () => void;
  children: ReactNode;
  /** Wider, for side-by-side content (Run again's compare). */
  wide?: boolean;
}) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  return (
    <div className="modal-scrim" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className={`modal clay${wide ? " modal-wide" : ""}`} role="dialog" aria-modal="true" aria-label={title}>
        <div className="row" style={{ marginBottom: 20 }}>
          <h2 style={{ fontSize: 24 }}>{title}</h2>
          <div className="spacer" />
          <button className="btn btn-icon btn-sm" onClick={onClose} aria-label="Close">
            <X size={16} />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}
