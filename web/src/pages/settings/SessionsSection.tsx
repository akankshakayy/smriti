import { LogOut, Monitor, Smartphone } from "lucide-react";
import { useState } from "react";

import { toast } from "../../lib/toast";
import * as api from "../../api/endpoints";
import type { SessionInfo } from "../../api/types";
import { useAuth } from "../../auth/AuthContext";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { ErrorAlert, Loading } from "../../components/ui";
import { formatDateTime } from "../../lib/format";
import { useAsync } from "../../lib/useAsync";

/** "Chrome on Windows" from a User-Agent; the raw string when nothing matches. */
export function deviceName(agent: string | null): string {
  if (!agent) return "Unknown device";
  const browser = /Edg\//.test(agent) ? "Edge" : /OPR\//.test(agent) ? "Opera" : /Firefox\//.test(agent) ? "Firefox"
    : /Chrome\//.test(agent) ? "Chrome" : /Safari\//.test(agent) ? "Safari" : null;
  const os = /Android/.test(agent) ? "Android" : /iPhone|iPad/.test(agent) ? "iOS" : /Windows/.test(agent) ? "Windows"
    : /Mac OS X|Macintosh/.test(agent) ? "macOS" : /Linux/.test(agent) ? "Linux" : null;
  if (browser && os) return `${browser} on ${os}`;
  return browser ?? os ?? agent.slice(0, 60);
}

export function SessionsSection() {
  const sessions = useAsync(() => api.listMySessions(), []);
  const { signOut } = useAuth();
  const [confirm, setConfirm] = useState<SessionInfo | "all">();
  const [error, setError] = useState<string>();

  return (
    <section className="card" aria-labelledby="sessions-title">
      <h2 className="card-title" id="sessions-title">Signed-in devices</h2>
      <ErrorAlert error={sessions.error ?? error} />
      {!sessions.data ? (
        sessions.error ? null : <Loading label="Loading sessions" />
      ) : (
        <ul className="session-list">
          {sessions.data.map((s) => {
            const name = deviceName(s.device);
            const phone = /Android|iOS/.test(name);
            return (
              <li key={s.id} className="session-row">
                {phone ? <Smartphone size={20} aria-hidden /> : <Monitor size={20} aria-hidden />}
                <div style={{ minWidth: 0, flex: 1 }}>
                  <div className="session-name">
                    {name} {s.current && <span className="pill pill-mint">This device</span>}
                  </div>
                  <div className="faint settings-hint">
                    {s.started_at ? `Signed in ${formatDateTime(s.started_at)} · ` : ""}last active {formatDateTime(s.last_active_at)} · ends {formatDateTime(s.ends_at)}
                  </div>
                </div>
                {!s.current && (
                  <button type="button" className="btn btn-sm" onClick={() => setConfirm(s)}>
                    Sign out
                  </button>
                )}
              </li>
            );
          })}
        </ul>
      )}
      <button type="button" className="btn btn-danger" onClick={() => setConfirm("all")}>
        <LogOut size={16} /> Sign out everywhere
      </button>
      <p className="faint settings-hint">Ends every session at once, this one too. Use it if you lost a device or signed in somewhere you shouldn't stay.</p>
      {confirm && (
        <ConfirmDialog
          title={confirm === "all" ? "Sign out everywhere?" : `Sign out ${deviceName(confirm.device)}?`}
          message={confirm === "all"
            ? "Every device, this one included, is signed out at once. You will need to sign in again."
            : "That device is signed out at once and needs to sign in again."}
          confirmLabel={confirm === "all" ? "Sign out everywhere" : "Sign out"}
          onClose={() => setConfirm(undefined)}
          onConfirm={async () => {
            setError(undefined);
            if (confirm === "all") {
              await api.signOutEverywhere();
              signOut();
              return;
            }
            await api.signOutSession(confirm.id);
            toast(`${deviceName(confirm.device)} is signed out.`);
            await sessions.reload();
          }}
        />
      )}
    </section>
  );
}
