import { Activity, AudioLines, Building2, Gauge, KeyRound, Plus, ShieldCheck, Trash2 } from "lucide-react";
import { type FormEvent, useState } from "react";
import { Link } from "react-router-dom";

import * as api from "../../api/endpoints";
import { ConfirmDialog } from "../../components/ConfirmDialog";
import { ErrorAlert, Loading } from "../../components/ui";
import { formatDateTime } from "../../lib/format";
import { useAsync } from "../../lib/useAsync";
import { toast, toastError } from "../../lib/toast";

const split = (text: string) => text.split(",").map((s) => s.trim()).filter(Boolean);

export function AdminSection({ operator }: { operator: boolean }) {
  return (
    <div className="settings-stack">
      <section className="card" aria-labelledby="admin-pages">
        <h2 className="card-title" id="admin-pages">Administration</h2>
        <div className="settings-links">
          <Link className="settings-link" to="/admin/organization">
            <Building2 size={18} />
            <span>
              <strong>Organization</strong>
              <span className="faint">Name, logo, sign-in domain, retention{operator ? ", cloud allow-list" : ""}</span>
            </span>
          </Link>
          <Link className="settings-link" to="/admin/users">
            <ShieldCheck size={18} />
            <span>
              <strong>Users and roles</strong>
              <span className="faint">Invite people, change roles, deactivate</span>
            </span>
          </Link>
          <Link className="settings-link" to="/admin/voice-enrollment">
            <AudioLines size={18} />
            <span>
              <strong>Voice enrollment</strong>
              <span className="faint">Who has a voice profile (status only)</span>
            </span>
          </Link>
          <Link className="settings-link" to="/admin/performance">
            <Gauge size={18} />
            <span>
              <strong>Performance</strong>
              <span className="faint">Speed, cost and quality, numbers only</span>
            </span>
          </Link>
          {operator && (
            <Link className="settings-link" to="/admin/status">
              <Activity size={18} />
              <span>
                <strong>Status</strong>
                <span className="faint">Health, backups, workers</span>
              </span>
            </Link>
          )}
        </div>
      </section>
      <Directory />
      <Providers />
      <ServiceTokens />
    </div>
  );
}

function Directory() {
  const terms = useAsync(() => api.adminListGlossary(), []);
  const people = useAsync(() => api.adminListPeople(), []);
  const [error, setError] = useState<string>();
  const [term, setTerm] = useState({ term: "", aliases: "", expansion: "" });
  const [person, setPerson] = useState({ name: "", aliases: "", role: "" });
  const [remove, setRemove] = useState<{ kind: "term" | "person"; id: string; name: string }>();

  async function run(work: () => Promise<unknown>) {
    setError(undefined);
    try {
      await work();
      toast("Added.");
    } catch (err) {
      setError((err as Error).message);
      toastError(err, "Couldn't add it");
    }
  }

  return (
    <section className="card" aria-labelledby="directory-title">
      <h2 className="card-title" id="directory-title">Glossary and people</h2>
      <p className="faint settings-hint" style={{ marginTop: 0 }}>
        Spellings and names Smriti uses when it writes transcripts and summaries.
      </p>
      <ErrorAlert error={error ?? terms.error ?? people.error} />
      <div className="settings-two">
        <div>
          <h3 className="settings-sub">Glossary ({terms.data?.length ?? 0})</h3>
          <form className="settings-inline-form" onSubmit={(e: FormEvent) => {
            e.preventDefault();
            void run(async () => {
              await api.adminAddGlossary({ term: term.term, aliases: split(term.aliases), expansion: term.expansion });
              setTerm({ term: "", aliases: "", expansion: "" });
              await terms.reload();
            });
          }}>
            <input className="input" placeholder="Term" aria-label="Term" value={term.term} required onChange={(e) => setTerm({ ...term, term: e.target.value })} />
            <input className="input" placeholder="Meaning" aria-label="Meaning" value={term.expansion} required onChange={(e) => setTerm({ ...term, expansion: e.target.value })} />
            <input className="input" placeholder="Other spellings, comma-separated" aria-label="Other spellings" value={term.aliases} onChange={(e) => setTerm({ ...term, aliases: e.target.value })} />
            <button className="btn" type="submit"><Plus size={16} /> Add term</button>
          </form>
          {!terms.data ? <Loading label="Loading glossary" /> : (
            <ul className="settings-list">
              {terms.data.map((t) => (
                <li key={t.id}>
                  <span><strong>{t.term}</strong> <span className="faint">{t.expansion}</span></span>
                  <button type="button" className="btn btn-icon btn-sm btn-ghost" aria-label={`Remove ${t.term}`}
                          onClick={() => setRemove({ kind: "term", id: t.id, name: t.term })}>
                    <Trash2 size={15} />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
        <div>
          <h3 className="settings-sub">People ({people.data?.length ?? 0})</h3>
          <form className="settings-inline-form" onSubmit={(e: FormEvent) => {
            e.preventDefault();
            void run(async () => {
              await api.adminAddPerson({ name: person.name, aliases: split(person.aliases), role: person.role || null });
              setPerson({ name: "", aliases: "", role: "" });
              await people.reload();
            });
          }}>
            <input className="input" placeholder="Name" aria-label="Person's name" value={person.name} required onChange={(e) => setPerson({ ...person, name: e.target.value })} />
            <input className="input" placeholder="Role (optional)" aria-label="Role" value={person.role} onChange={(e) => setPerson({ ...person, role: e.target.value })} />
            <input className="input" placeholder="Other spellings, comma-separated" aria-label="Other spellings of the name" value={person.aliases} onChange={(e) => setPerson({ ...person, aliases: e.target.value })} />
            <button className="btn" type="submit"><Plus size={16} /> Add person</button>
          </form>
          {!people.data ? <Loading label="Loading people" /> : (
            <ul className="settings-list">
              {people.data.map((p) => (
                <li key={p.id}>
                  <span><strong>{p.name}</strong> <span className="faint">{p.role ?? ""}</span></span>
                  <button type="button" className="btn btn-icon btn-sm btn-ghost" aria-label={`Remove ${p.name}`}
                          onClick={() => setRemove({ kind: "person", id: p.id, name: p.name })}>
                    <Trash2 size={15} />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
      {remove && (
        <ConfirmDialog
          title={`Remove ${remove.name}?`}
          message="New transcripts and summaries stop using this entry. Existing ones stay as they are."
          confirmLabel="Remove"
          onClose={() => setRemove(undefined)}
          onConfirm={async () => {
            if (remove.kind === "term") {
              await api.adminDeleteGlossary(remove.id);
              await terms.reload();
            } else {
              await api.adminDeletePerson(remove.id);
              await people.reload();
            }
            toast(`${remove.name} removed.`);
          }}
        />
      )}
    </section>
  );
}

function Providers() {
  const rows = useAsync(() => api.adminProviderSettings(), []);
  const groups = [...new Set((rows.data ?? []).map((r) => r.group))];
  return (
    <section className="card" aria-labelledby="providers-title">
      <h2 className="card-title" id="providers-title">Providers and thresholds</h2>
      <p className="faint settings-hint" style={{ marginTop: 0 }}>
        Set in the deployment configuration and changed through a reviewed deployment. Shown here read-only.
      </p>
      <ErrorAlert error={rows.error} />
      {!rows.data ? (rows.error ? null : <Loading label="Loading settings" />) : groups.map((g) => (
        <div key={g} className="config-group">
          <h3 className="settings-sub">{g}</h3>
          <dl className="config-list">
            {rows.data!.filter((r) => r.group === g).map((r) => (
              <div key={r.env}>
                <dt>{r.label}</dt>
                <dd><code>{r.value}</code> <span className="faint">{r.env}</span></dd>
              </div>
            ))}
          </dl>
        </div>
      ))}
    </section>
  );
}

function ServiceTokens() {
  const tokens = useAsync(() => api.adminListServiceTokens(), []);
  const [revoke, setRevoke] = useState<{ id: string; name: string }>();
  return (
    <section className="card" aria-labelledby="tokens-title">
      <h2 className="card-title" id="tokens-title">
        <KeyRound size={19} /> Service tokens
      </h2>
      <p className="faint settings-hint" style={{ marginTop: 0 }}>
        Workers on the server (transcription, on-premises AI) sign in with these. New ones are set up during deployment.
      </p>
      <ErrorAlert error={tokens.error} />
      {!tokens.data ? (tokens.error ? null : <Loading label="Loading tokens" />) : tokens.data.length === 0 ? (
        <p className="muted" style={{ margin: 0 }}>No service tokens.</p>
      ) : (
        <ul className="settings-list">
          {tokens.data.map((t) => (
            <li key={t.id}>
              <span>
                <strong>{t.name}</strong> <span className="pill">{t.scope}</span>{" "}
                <span className="faint">
                  {t.revoked_at ? `revoked ${formatDateTime(t.revoked_at)}` : t.alive ? "worker online" : t.last_seen_at ? `last seen ${formatDateTime(t.last_seen_at)}` : "never used"}
                </span>
              </span>
              {!t.revoked_at && (
                <button type="button" className="btn btn-sm" onClick={() => setRevoke({ id: t.id, name: t.name })}>Revoke</button>
              )}
            </li>
          ))}
        </ul>
      )}
      {revoke && (
        <ConfirmDialog
          title={`Revoke ${revoke.name}?`}
          message="The worker using it stops at once and cannot sign in again until a new token is deployed."
          confirmLabel="Revoke token"
          onClose={() => setRevoke(undefined)}
          onConfirm={async () => {
            await api.adminRevokeServiceToken(revoke.id);
            await tokens.reload();
            toast("Token revoked.");
          }}
        />
      )}
    </section>
  );
}
