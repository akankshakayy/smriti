import { ShieldCheck, UserPlus } from "lucide-react";
import { useState, type FormEvent } from "react";

import * as api from "../api/endpoints";
import type { Role, User } from "../api/types";
import { useUser } from "../auth/AuthContext";
import { ErrorAlert, Loading, Modal } from "../components/ui";
import { initials } from "../lib/format";
import { useAsync } from "../lib/useAsync";

export function AdminUsersPage() {
  const me = useUser();
  const users = useAsync(api.adminListUsers, []);
  const [creating, setCreating] = useState(false);
  const [error, setError] = useState<string>();

  async function update(user: User, change: Partial<{ role: Role; is_active: boolean }>) {
    setError(undefined);
    try {
      await api.adminUpdateUser(user.id, change);
      await users.reload();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">People</h1>
          <p className="page-sub">Who can sign in to Smriti, and what they can do.</p>
        </div>
        <div className="spacer" />
        <button className="btn btn-primary" onClick={() => setCreating(true)}>
          <UserPlus size={18} /> Add person
        </button>
      </header>

      <section className="clay card">
        <div className="stack">
          <ErrorAlert error={error ?? users.error} />
          {users.loading && !users.data ? (
            <Loading label="Loading people" />
          ) : (
            <div className="table-wrap">
              <table className="table">
                <thead>
                  <tr>
                    <th>Person</th>
                    <th>Role</th>
                    <th>Status</th>
                    <th aria-label="Actions" />
                  </tr>
                </thead>
                <tbody>
                  {(users.data ?? []).map((u) => (
                    <tr key={u.id}>
                      <td>
                        <div className="row">
                          <div className="avatar" style={{ width: 34, height: 34, borderRadius: 12, fontSize: 13 }}>
                            {initials(u.display_name || u.username)}
                          </div>
                          <div>
                            <div>{u.display_name || u.username}</div>
                            <div className="faint" style={{ fontSize: 12.5 }}>@{u.username}</div>
                          </div>
                        </div>
                      </td>
                      <td>
                        <select
                          className="select"
                          style={{ minHeight: 38, width: 130 }}
                          value={u.role}
                          disabled={u.id === me.id}
                          onChange={(e) => update(u, { role: e.target.value as Role })}
                          aria-label={`Role of ${u.username}`}
                        >
                          <option value="member">Member</option>
                          <option value="admin">Admin</option>
                        </select>
                      </td>
                      <td>
                        <span className={`pill ${u.is_active ? "pill-mint" : "pill-coral"}`}>{u.is_active ? "Active" : "Deactivated"}</span>
                      </td>
                      <td style={{ textAlign: "right" }}>
                        {u.id !== me.id && (
                          <button className="btn btn-sm" onClick={() => update(u, { is_active: !u.is_active })}>
                            {u.is_active ? "Deactivate" : "Reactivate"}
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>

      {creating && (
        <CreateUserModal
          onClose={() => setCreating(false)}
          onCreated={async () => {
            setCreating(false);
            await users.reload();
          }}
        />
      )}
    </>
  );
}

function CreateUserModal({ onClose, onCreated }: { onClose: () => void; onCreated: () => Promise<void> }) {
  const [username, setUsername] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      await api.adminCreateUser({ username: username.trim(), password, display_name: displayName.trim() || undefined, role });
      await onCreated();
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <Modal title="Add a person" onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <div className="form-grid">
          <label className="field">
            <span className="field-label">Username</span>
            <input className="input" value={username} onChange={(e) => setUsername(e.target.value)} required autoFocus autoComplete="off" />
          </label>
          <label className="field">
            <span className="field-label">Display name</span>
            <input className="input" value={displayName} onChange={(e) => setDisplayName(e.target.value)} autoComplete="off" />
          </label>
        </div>
        <label className="field">
          <span className="field-label">Temporary password</span>
          <input className="input" type="password" value={password} onChange={(e) => setPassword(e.target.value)} required autoComplete="new-password" />
        </label>
        <label className="field">
          <span className="field-label">Role</span>
          <select className="select" value={role} onChange={(e) => setRole(e.target.value as Role)}>
            <option value="member">Member: sees their own and shared meetings</option>
            <option value="admin">Admin: sees every meeting, manages people</option>
          </select>
        </label>
        <ErrorAlert error={error} />
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn btn-ghost" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={busy}>
            <ShieldCheck size={17} /> Create
          </button>
        </div>
      </form>
    </Modal>
  );
}
