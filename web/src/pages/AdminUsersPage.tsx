import { Check, Copy, KeyRound, Link2, UserPlus, Users } from "lucide-react";
import { useState, type FormEvent } from "react";

import { useConfirm } from "../components/ConfirmDialog";
import * as api from "../api/endpoints";
import type { AdminUser, BulkInviteRow, Role, SetupLink } from "../api/types";
import { useUser } from "../auth/AuthContext";
import { ErrorAlert, Loading, Modal } from "../components/ui";
import { formatDateTime, initials } from "../lib/format";
import { useAsync } from "../lib/useAsync";
import { usePageTitle } from "../lib/title";
import { EmailLink } from "../components/ContactLink";
import { toast } from "../lib/toast";

/** The link the person opens to choose their own password. The token sits in the
 *  fragment (#token=…): browsers never send it to a server or in a Referer header. */
export function setupUrl(token: string): string {
  return `${window.location.origin}${import.meta.env.BASE_URL}set-password#token=${encodeURIComponent(token)}`;
}

/** "Name, e-mail" per line (comma, tab or semicolon; a header row is skipped). */
export function parsePeople(text: string): { display_name: string; email: string }[] {
  return text
    .split(/\r?\n/)
    .map((line) => line.split(/[,;\t]/).map((part) => part.trim()))
    .filter((parts) => parts.length >= 2 && parts[0] && parts[1] && parts[1].includes("@"))
    .map(([display_name, email]) => ({ display_name, email }));
}

const ROLE_OPTIONS = (
  <>
    <option value="member">Member: their own meetings and meetings shared with them</option>
    <option value="admin">Admin: people, tools and settings (no meeting content by default)</option>
  </>
);

export function AdminUsersPage() {
  usePageTitle("Admin", "People");
  const me = useUser();
  const users = useAsync(api.adminListUsers, []);
  const [dialog, setDialog] = useState<"one" | "many">();
  const [link, setLink] = useState<SetupLink>();
  const [error, setError] = useState<string>();
  const [confirmDialog, ask] = useConfirm();
  const [notice, setNotice] = useState<string>();

  async function update(user: AdminUser, change: Partial<{ role: Role; is_active: boolean }>) {
    setError(undefined);
    setNotice(undefined);
    try {
      const result = await api.adminUpdateUser(user.id, change);
      if (result.admin_grant_request_id) {
        setNotice(
          `Making ${user.display_name || user.username} an admin needs another admin's approval. ` +
            "The request is waiting under Approval requests.",
        );
      }
      if (!result.admin_grant_request_id) toast(`${user.display_name || user.username} updated.`);
      await users.reload();
    } catch (err) {
      setError((err as Error).message);
    }
  }

  async function newLink(user: AdminUser) {
    setError(undefined);
    try {
      setLink(await api.adminNewSetupLink(user.id));
    } catch (err) {
      setError((err as Error).message);
    }
  }

  return (
    <>
      {confirmDialog}
      <header className="page-head">
        <div>
          <h1 className="page-title">People</h1>
          <p className="page-sub">
            Who can sign in to Smriti. New people get a one-time link to choose their own password: nobody types or sends a password.
          </p>
        </div>
        <div className="spacer" />
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          <button className="btn" onClick={() => setDialog("many")}>
            <Users size={18} /> Add several
          </button>
          <button className="btn btn-primary" onClick={() => setDialog("one")}>
            <UserPlus size={18} /> Add person
          </button>
        </div>
      </header>

      <section className="clay card">
        <div className="stack">
          <ErrorAlert error={error ?? users.error} />
          {notice && (
            <div className="alert alert-info" role="status">
              {notice}
            </div>
          )}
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
                            <div className="faint" style={{ fontSize: 12.5 }}>
                              @{u.username}
                              {u.email ? <> · <EmailLink email={u.email} /></> : ""}
                              {u.google ? " · Google" : ""}
                            </div>
                          </div>
                        </div>
                      </td>
                      <td>
                        <select
                          className="select"
                          style={{ minHeight: 38, width: 130 }}
                          value={u.role}
                          disabled={u.id === me.id}
                          title={u.id === me.id ? "Nobody can change their own role" : undefined}
                          onChange={(e) => update(u, { role: e.target.value as Role })}
                          aria-label={`Role of ${u.username}`}
                        >
                          <option value="member">Member</option>
                          <option value="admin">Admin</option>
                        </select>
                      </td>
                      <td>
                        {!u.is_active ? (
                          <span className="pill pill-coral">Deactivated</span>
                        ) : u.invite_pending ? (
                          <span className="pill pill-sun">Invited: password not set</span>
                        ) : (
                          <span className="pill pill-mint">Active</span>
                        )}
                      </td>
                      <td style={{ textAlign: "right" }}>
                        <div className="row" style={{ gap: 6, justifyContent: "flex-end", flexWrap: "wrap" }}>
                          {u.is_active && u.auth_provider === "local" && u.id !== me.id && (
                            <button className="btn btn-sm" onClick={() => void newLink(u)}>
                              <KeyRound size={14} /> {u.invite_pending ? "New link" : "Password reset link"}
                            </button>
                          )}
                          {u.id !== me.id && (
                            <button className="btn btn-sm" onClick={() => u.is_active
                              ? ask({
                                  title: `Deactivate ${u.display_name || u.username}?`,
                                  message: "They are signed out at once and cannot sign in until reactivated. Their meetings and data stay.",
                                  confirmLabel: "Deactivate",
                                  onConfirm: () => update(u, { is_active: false }),
                                })
                              : void update(u, { is_active: true })}>
                              {u.is_active ? "Deactivate" : "Reactivate"}
                            </button>
                          )}
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>

      {dialog === "one" && (
        <InviteModal
          onClose={() => setDialog(undefined)}
          onCreated={async (created) => {
            setDialog(undefined);
            setLink(created);
            await users.reload();
          }}
        />
      )}
      {dialog === "many" && <BulkInviteModal onClose={() => setDialog(undefined)} onDone={() => void users.reload()} />}
      {link && <LinkModal link={link} onClose={() => setLink(undefined)} />}
    </>
  );
}

function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      className="btn btn-sm"
      onClick={() =>
        void navigator.clipboard?.writeText(text).then(() => {
          setCopied(true);
          window.setTimeout(() => setCopied(false), 1500);
        })
      }
    >
      {copied ? <Check size={14} /> : <Copy size={14} />} {copied ? "Copied" : label}
    </button>
  );
}

function LinkHint({ expiresAt }: { expiresAt: string }) {
  return (
    <p className="faint my-hint">
      Send it to them yourself (Teams or e-mail). It works once, until {formatDateTime(expiresAt)}, and lets them choose their own
      password. Smriti keeps no copy: if it is lost, make a new one from this page.
    </p>
  );
}

function LinkModal({ link, onClose }: { link: SetupLink; onClose: () => void }) {
  const url = setupUrl(link.setup_token);
  return (
    <Modal title={`Sign-in link for ${link.user.display_name}`} onClose={onClose}>
      <div className="stack">
        <p>
          Username <b>{link.user.username}</b>
          {link.user.email ? (
            <>
              {" "}
              (or <b><EmailLink email={link.user.email} /></b>)
            </>
          ) : null}
        </p>
        <div className="row" style={{ gap: 8 }}>
          <input className="input" readOnly value={url} aria-label="One-time link" onFocus={(e) => e.target.select()} />
          <CopyButton text={url} />
        </div>
        <LinkHint expiresAt={link.expires_at} />
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn btn-primary" onClick={onClose}>
            Done
          </button>
        </div>
      </div>
    </Modal>
  );
}

function InviteModal({ onClose, onCreated }: { onClose: () => void; onCreated: (link: SetupLink) => Promise<void> }) {
  const [displayName, setDisplayName] = useState("");
  const [email, setEmail] = useState("");
  const [username, setUsername] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      await onCreated(
        await api.adminInviteUser({ display_name: displayName.trim(), email: email.trim(), username: username.trim() || undefined, role }),
      );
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
            <span className="field-label">Name</span>
            <input className="input" value={displayName} onChange={(e) => setDisplayName(e.target.value)} required autoFocus autoComplete="off" />
          </label>
          <label className="field">
            <span className="field-label">E-mail</span>
            <input className="input" type="email" value={email} onChange={(e) => setEmail(e.target.value)} required autoComplete="off" />
          </label>
        </div>
        <label className="field">
          <span className="field-label">Username (optional: the part of the e-mail before @)</span>
          <input className="input" value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="off" />
        </label>
        <label className="field">
          <span className="field-label">Role</span>
          <select className="select" value={role} onChange={(e) => setRole(e.target.value as Role)}>
            {ROLE_OPTIONS}
          </select>
        </label>
        <ErrorAlert error={error} />
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn btn-ghost" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={busy}>
            <Link2 size={17} /> Create and get link
          </button>
        </div>
      </form>
    </Modal>
  );
}

function BulkInviteModal({ onClose, onDone }: { onClose: () => void; onDone: () => void }) {
  const [text, setText] = useState("");
  const [role, setRole] = useState<Role>("member");
  const [rows, setRows] = useState<BulkInviteRow[]>();
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const people = parsePeople(text);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      setRows(await api.adminBulkInvite(people, role));
      onDone();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  if (rows) {
    const created = rows.filter((r) => r.result);
    const all = created.map((r) => `${r.display_name} (${r.result!.user.username}): ${setupUrl(r.result!.setup_token)}`).join("\n");
    return (
      <Modal title={`${created.length} of ${rows.length} accounts created`} onClose={onClose}>
        <div className="stack">
          <div className="table-wrap">
            <table className="table">
              <thead>
                <tr>
                  <th>Person</th>
                  <th>Result</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r, i) => (
                  <tr key={`${r.email}-${i}`}>
                    <td>
                      <div>{r.display_name}</div>
                      <div className="faint" style={{ fontSize: 12.5 }}>
                        <EmailLink email={r.email} />
                      </div>
                    </td>
                    <td>
                      {r.result ? (
                        <div className="row" style={{ gap: 6 }}>
                          <span className="faint">@{r.result.user.username}</span>
                          <CopyButton text={setupUrl(r.result.setup_token)} label="Copy link" />
                        </div>
                      ) : (
                        <span className="danger-text">{r.error}</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {created.length > 0 && <LinkHint expiresAt={created[0].result!.expires_at} />}
          <div className="row" style={{ justifyContent: "flex-end", gap: 8 }}>
            {created.length > 0 && <CopyButton text={all} label="Copy all links" />}
            <button type="button" className="btn btn-primary" onClick={onClose}>
              Done
            </button>
          </div>
        </div>
      </Modal>
    );
  }

  return (
    <Modal title="Add several people" onClose={onClose}>
      <form className="stack" onSubmit={submit}>
        <label className="field">
          <span className="field-label">One person per line: name, e-mail (pasted from a spreadsheet works too)</span>
          <textarea
            className="input"
            rows={8}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={"Priya Sharma, priya.sharma@example.com\nRavi Kumar, ravi.kumar@example.com"}
            required
            autoFocus
          />
        </label>
        <label className="field">
          <span className="field-label">Role for everyone</span>
          <select className="select" value={role} onChange={(e) => setRole(e.target.value as Role)}>
            {ROLE_OPTIONS}
          </select>
        </label>
        <p className="faint my-hint">
          {people.length} {people.length === 1 ? "person" : "people"} found. Usernames are the part of each e-mail before @.
        </p>
        <ErrorAlert error={error} />
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn btn-ghost" onClick={onClose}>
            Cancel
          </button>
          <button className="btn btn-primary" disabled={busy || people.length === 0 || people.length > 200}>
            <Users size={17} /> Create {people.length || ""} and get links
          </button>
        </div>
      </form>
    </Modal>
  );
}
