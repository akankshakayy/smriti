import { ArrowRight, Lock, LogIn, User as UserIcon } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import * as api from "../api/endpoints";
import type { SignInProviders } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { AppFooter } from "../components/AppFooter";
import { ErrorAlert, Logo } from "../components/ui";
import { signinErrorMessage, takeSigninError } from "../lib/signin";
import { usePageTitle } from "../lib/title";

export function LoginPage() {
  usePageTitle("Sign in");
  const { signIn } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  // Until the server answers (or if it can't), the password form shows as before.
  const [providers, setProviders] = useState<SignInProviders>();
  const [googleError] = useState(takeSigninError);

  useEffect(() => {
    api.signInProviders().then(setProviders, () => undefined);
  }, []);

  const google = providers?.google ?? false;
  const passwordOn = providers?.password ?? true;
  // null: several organizations sign in here, so no single domain to name.
  const domain = providers ? providers.google_domain : "eko.co.in";

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(undefined);
    try {
      await signIn(username.trim(), password);
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  const passwordFields = (
    <div className="stack">
      <label className="field">
        <span className="field-label">Username or e-mail</span>
        <div className="input-icon">
          <UserIcon size={18} />
          <input
            className="input"
            autoComplete="username"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            required
            autoFocus={!google}
          />
        </div>
      </label>
      <label className="field">
        <span className="field-label">Password</span>
        <div className="input-icon">
          <Lock size={18} />
          <input
            className="input"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </div>
      </label>

      <ErrorAlert error={error} />

      <button
        className={google ? "btn" : "btn btn-primary"}
        style={{ minHeight: 52, marginTop: 6 }}
        disabled={busy}
      >
        {busy ? <span className="spinner" style={google ? undefined : { borderTopColor: "var(--on-primary)" }} /> : <>Sign in <ArrowRight size={18} /></>}
      </button>
    </div>
  );

  return (
    <div className="login">
      <section className="login-hero">
        <div className="login-orb-float">
          <Logo size={104} />
        </div>
        <h1 className="login-title">
          Every meeting,
          <br />
          <span className="gradient-text">remembered.</span>
        </h1>
        <p className="login-copy">
          Smriti transcribes your meetings in English, Hindi and Hinglish, and keeps every
          word searchable, private, and on your own servers.
        </p>
        <div className="login-chips">
          <span className="pill pill-violet">On-premises</span>
          <span className="pill pill-violet">Cited answers</span>
          <span className="pill pill-violet">Audited access</span>
        </div>
      </section>

      <form className="login-card clay rise" onSubmit={submit}>
        <h2 style={{ fontSize: 28 }}>Welcome back</h2>
        <p className="muted" style={{ margin: "6px 0 26px", fontWeight: 650 }}>
          Sign in to your organization's memory.
        </p>

        <div className="stack">
          {googleError && <ErrorAlert error={signinErrorMessage(googleError, domain ?? undefined)} />}
          {google && (
            <>
              <a className="btn btn-primary" style={{ minHeight: 52 }} href={api.googleStartUrl()}>
                <LogIn size={18} /> Sign in with Google
              </a>
              <p className="faint" style={{ margin: 0, fontSize: 13.5, textAlign: "center" }}>
                {domain ? `Use your Eko Google account (…@${domain}).` : "Use your work Google account."}
              </p>
            </>
          )}
          {google && passwordOn && (
            <div className="faint" style={{ textAlign: "center", fontWeight: 700 }}>
              or
            </div>
          )}
          {passwordOn ? (
            passwordFields
          ) : (
            <details>
              <summary className="faint" style={{ cursor: "pointer", fontWeight: 700 }}>
                Emergency admin sign-in
              </summary>
              <p className="faint" style={{ fontSize: 13.5 }}>
                Only for the emergency admin account. Every use is recorded and shown to admins.
              </p>
              {passwordFields}
            </details>
          )}
        </div>
      </form>
      <AppFooter version={providers?.version} release={providers?.release} supportEmail={providers?.support_email} />
    </div>
  );
}
