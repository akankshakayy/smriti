import { Building2, ImagePlus, Save, Trash2 } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import { useConfirm } from "../components/ConfirmDialog";
import * as api from "../api/endpoints";
import type { OrganizationSettings, OrgSetting } from "../api/types";
import { ErrorAlert, Loading } from "../components/ui";
import { useAsync } from "../lib/useAsync";
import { usePageTitle } from "../lib/title";
import { toast } from "../lib/toast";

const SOURCE: Record<OrgSetting<unknown>["source"], string> = {
  organization: "set here",
  install: "install default",
  none: "not set",
};

function Source({ setting }: { setting: OrgSetting<unknown> }) {
  return <span className="pill pill-violet">{SOURCE[setting.source]}</span>;
}

/** "a@x, b@x" or one per line -> list; empty -> null (back to the default). */
export function parseList(text: string): string[] | null {
  const items = text
    .split(/[\n,;]/)
    .map((v) => v.trim())
    .filter(Boolean);
  return items.length ? items : null;
}

/** The organization's own settings (plan 22.2): name, branding, admin e-mails,
 *  retention; the sign-in domain and cloud allow-list are shown, and only the
 *  operator's admins can change them. */
export function AdminOrganizationPage() {
  usePageTitle("Admin", "Organization");
  const org = useAsync(api.adminGetOrganization, []);
  return (
    <>
      <header className="page-head">
        <div>
          <h1 className="page-title">Organization</h1>
          <p className="page-sub">Settings that belong to your organization. Every change is recorded.</p>
        </div>
      </header>
      <ErrorAlert error={org.error} />
      {org.loading && !org.data ? (
        <Loading label="Loading settings" />
      ) : org.data ? (
        <OrganizationForm org={org.data} onSaved={() => void org.reload()} />
      ) : null}
    </>
  );
}

function OrganizationForm({ org, onSaved }: { org: OrganizationSettings; onSaved: () => void }) {
  const operator = org.is_operator;
  const [name, setName] = useState(org.name);
  const [brand, setBrand] = useState(org.brand_name.source === "organization" ? (org.brand_name.value ?? "") : "");
  const [admins, setAdmins] = useState((org.admin_emails.source === "organization" ? org.admin_emails.value ?? [] : []).join("\n"));
  const [retention, setRetention] = useState(org.retention_days.value ? String(org.retention_days.value) : "");
  const [language, setLanguage] = useState(org.summary_language?.source === "organization" ? (org.summary_language.value ?? "") : "");
  const [domain, setDomain] = useState(org.sign_in_domain.source === "organization" ? (org.sign_in_domain.value ?? "") : "");
  const [cloud, setCloud] = useState((org.cloud_allowed_recordings.source === "organization" ? org.cloud_allowed_recordings.value ?? [] : []).join("\n"));
  const allLlmNow = Boolean(org.cloud_llm_all_meetings?.value);
  const [allLlm, setAllLlm] = useState(allLlmNow);
  const [error, setError] = useState<string>();
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => setSaved(false), [name, brand, admins, retention, language, domain, cloud, allLlm]);

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      await api.adminUpdateOrganization({
        name: name.trim(),
        brand_name: brand.trim() || null,
        admin_emails: parseList(admins),
        retention_days: retention ? Number(retention) : null,
        summary_language: language ? (language as "English" | "Hindi") : null,
        ...(operator ? { sign_in_domain: domain.trim() || null, cloud_allowed_recordings: parseList(cloud) } : {}),
        ...(operator && allLlm !== allLlmNow ? { cloud_llm_all_meetings: allLlm } : {}),
      });
      setSaved(true);
      toast("Organization settings saved.");
      onSaved();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="stack" onSubmit={save}>
      <section className="clay card stack" aria-label="Name and branding">
        <h2 className="card-title">
          <Building2 size={18} /> Name and branding
        </h2>
        <label className="field">
          <span className="field-label">Organization name</span>
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} required maxLength={200} />
        </label>
        <label className="field">
          <span className="field-label">
            App name shown to your people <Source setting={org.brand_name} />
          </span>
          <input className="input" value={brand} placeholder="Smriti" onChange={(e) => setBrand(e.target.value)} maxLength={100} />
        </label>
        <LogoEditor hasLogo={org.has_logo} onChanged={onSaved} />
      </section>

      <section className="clay card stack" aria-label="Sign-in">
        <h2 className="card-title">Sign-in</h2>
        <label className="field">
          <span className="field-label">
            Google Workspace domain <Source setting={org.sign_in_domain} />
          </span>
          {operator ? (
            <input className="input" value={domain} placeholder={org.sign_in_domain.value ?? "example.com"} onChange={(e) => setDomain(e.target.value)} />
          ) : (
            <p className="muted" style={{ margin: 0 }}>
              {org.sign_in_domain.value ?? "Not set"} · set by the operator of this install
            </p>
          )}
        </label>
        <label className="field">
          <span className="field-label">
            Admins at first sign-in (one e-mail per line) <Source setting={org.admin_emails} />
          </span>
          <textarea
            className="input"
            rows={3}
            value={admins}
            placeholder={(org.admin_emails.source === "install" ? org.admin_emails.value ?? [] : []).join("\n")}
            onChange={(e) => setAdmins(e.target.value)}
          />
        </label>
      </section>

      <section className="clay card stack" aria-label="Summaries">
        <h2 className="card-title">Summaries and action points</h2>
        <label className="field">
          <span className="field-label">
            Language {org.summary_language && <Source setting={org.summary_language} />}
          </span>
          <select className="input" value={language} onChange={(e) => setLanguage(e.target.value)} aria-label="Summary language">
            <option value="">English (default)</option>
            <option value="English">English</option>
            <option value="Hindi">Hindi</option>
          </select>
        </label>
        <p className="faint" style={{ margin: 0 }}>
          Summaries and action points are written in this language whatever was spoken; transcripts and quotes stay as said.
          A meeting owner can still choose another language for their summaries.
        </p>
      </section>

      <section className="clay card stack" aria-label="Data">
        <h2 className="card-title">Data</h2>
        <label className="field">
          <span className="field-label">Keep meetings for (days)</span>
          <input className="input" type="number" min={1} max={36500} value={retention} placeholder="Keep everything" onChange={(e) => setRetention(e.target.value)} />
        </label>
        {!org.retention_enforced && (
          <p className="faint" style={{ margin: 0 }}>
            Recorded only: Smriti does not delete meetings by age yet.
          </p>
        )}
        <div className="field">
          <span className="field-label">
            Meetings allowed for cloud processing (development only) <Source setting={org.cloud_allowed_recordings} />
          </span>
          {operator ? (
            <textarea className="input" rows={3} value={cloud} placeholder="One meeting id per line" onChange={(e) => setCloud(e.target.value)} />
          ) : (
            <p className="muted" style={{ margin: 0 }}>
              {(org.cloud_allowed_recordings.value ?? []).length} meeting(s) · set by the operator of this install
            </p>
          )}
        </div>
        {org.cloud_llm_all_meetings && (
          <div className="field">
            <span className="field-label">
              Cloud AI for every meeting (development only, temporary) <Source setting={org.cloud_llm_all_meetings} />
            </span>
            {operator ? (
              <label className="row" style={{ gap: 8, fontWeight: 700 }}>
                <input type="checkbox" checked={allLlm} onChange={(e) => setAllLlm(e.target.checked)} />
                Claude (a cloud AI service) writes the summaries and action points of every meeting, without listing each one.
                Audio and transcription stay on Eko&apos;s servers.
              </label>
            ) : (
              <p className="muted" style={{ margin: 0 }}>{allLlmNow ? "On" : "Off"} · set by the operator of this install</p>
            )}
          </div>
        )}
      </section>

      <ErrorAlert error={error} />
      {saved && (
        <div className="alert alert-info" role="status">
          Saved.
        </div>
      )}
      <div>
        <button className="btn btn-primary" disabled={busy}>
          <Save size={18} /> Save settings
        </button>
      </div>
    </form>
  );
}

function LogoEditor({ hasLogo, onChanged }: { hasLogo: boolean; onChanged: () => void }) {
  const [error, setError] = useState<string>();
  const [confirmDialog, ask] = useConfirm();
  async function upload(file: File | undefined) {
    if (!file) return;
    setError(undefined);
    try {
      await api.adminUploadLogo(file);
      onChanged();
      toast("Logo saved.");
    } catch (err) {
      setError((err as Error).message);
    }
  }
  async function remove() {
    setError(undefined);
    try {
      await api.adminDeleteLogo();
      onChanged();
      toast("Logo removed.");
    } catch (err) {
      setError((err as Error).message);
    }
  }
  return (
    <div className="field">
      {confirmDialog}
      <span className="field-label">Logo (PNG, JPEG or WebP, at most 256 KB)</span>
      <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
        <label className="btn btn-sm">
          <ImagePlus size={14} /> {hasLogo ? "Replace logo" : "Upload logo"}
          <input
            type="file"
            accept="image/png,image/jpeg,image/webp"
            aria-label="Logo file"
            style={{ display: "none" }}
            onChange={(e) => void upload(e.target.files?.[0])}
          />
        </label>
        {hasLogo && (
          <button type="button" className="btn btn-sm" onClick={() => ask({
            title: "Remove the logo?",
            message: "Everyone sees the Smriti mark instead. You can upload a logo again later.",
            confirmLabel: "Remove logo",
            onConfirm: remove,
          })}>
            <Trash2 size={14} /> Remove logo
          </button>
        )}
      </div>
      <ErrorAlert error={error} />
    </div>
  );
}
