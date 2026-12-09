import { ArrowRight, CheckCircle2, Lock } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import * as api from "../api/endpoints";
import type { SetupLinkInfo } from "../api/types";
import { ErrorAlert, Loading, Logo } from "../components/ui";
import { formatDateTime } from "../lib/format";
import { usePageTitle } from "../lib/title";

const MIN_LENGTH = 12;

/** The token from <app>/set-password#token=… (fragment: never sent to a server). */
export function tokenFromHash(hash: string): string {
  return new URLSearchParams(hash.replace(/^#/, "")).get("token") ?? "";
}

/** A one-time link from an admin (17.8): the person chooses their own password. No
 *  sign-in needed; the link is used up once the password is saved. */
export function SetPasswordPage() {
  usePageTitle("Set your password");
  const [token] = useState(() => tokenFromHash(window.location.hash));
  const [info, setInfo] = useState<SetupLinkInfo>();
  const [invalid, setInvalid] = useState<string>();
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState(false);

  useEffect(() => {
    // Keep the token out of the address bar and the browser history from now on.
    window.history.replaceState(null, "", window.location.pathname);
    if (!token) {
      setInvalid("This link is incomplete. Open the whole link you were sent.");
      return;
    }
    api.checkSetupLink(token).then(setInfo, (err: Error) => setInvalid(err.message));
  }, [token]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (password !== repeat) {
      setError("The two passwords are not the same.");
      return;
    }
    setBusy(true);
    setError(undefined);
    try {
      await api.setPasswordWithLink(token, password);
      setDone(true);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const home = import.meta.env.BASE_URL;
  return (
    <div className="login">
      <section className="login-hero">
        <div className="login-orb-float">
          <Logo size={104} />
        </div>
        <h1 className="login-title">
          Welcome to
          <br />
          <span className="gradient-text">Smriti.</span>
        </h1>
        <p className="login-copy">Choose your own password. Nobody else sees it, and this link works only once.</p>
      </section>

      <div className="login-card clay rise">
        {invalid ? (
          <>
            <h2 style={{ fontSize: 26 }}>This link cannot be used</h2>
            <p className="muted" style={{ margin: "8px 0 18px", fontWeight: 650 }}>
              {invalid} An admin can send you a new one.
            </p>
            <a className="btn" href={home}>
              Go to sign in
            </a>
          </>
        ) : done ? (
          <>
            <h2 style={{ fontSize: 26 }}>
              <CheckCircle2 size={24} /> Password saved
            </h2>
            <p className="muted" style={{ margin: "8px 0 18px", fontWeight: 650 }}>
              Sign in as <b>{info?.username}</b> with your new password.
            </p>
            <a className="btn btn-primary" href={home}>
              Sign in <ArrowRight size={18} />
            </a>
          </>
        ) : !info ? (
          <Loading label="Checking your link" />
        ) : (
          <form onSubmit={submit}>
            <h2 style={{ fontSize: 26 }}>Hello, {info.display_name}</h2>
            <p className="muted" style={{ margin: "6px 0 22px", fontWeight: 650 }}>
              Your username is <b>{info.username}</b>. This link works until {formatDateTime(info.expires_at)}.
            </p>
            <div className="stack">
              <label className="field">
                <span className="field-label">New password (at least {MIN_LENGTH} characters)</span>
                <div className="input-icon">
                  <Lock size={18} />
                  <input
                    className="input"
                    type="password"
                    autoComplete="new-password"
                    minLength={MIN_LENGTH}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    required
                    autoFocus
                  />
                </div>
              </label>
              <label className="field">
                <span className="field-label">The same password again</span>
                <div className="input-icon">
                  <Lock size={18} />
                  <input
                    className="input"
                    type="password"
                    autoComplete="new-password"
                    value={repeat}
                    onChange={(e) => setRepeat(e.target.value)}
                    required
                  />
                </div>
              </label>
              <ErrorAlert error={error} />
              <button className="btn btn-primary" style={{ minHeight: 52, marginTop: 6 }} disabled={busy}>
                Save my password <ArrowRight size={18} />
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
