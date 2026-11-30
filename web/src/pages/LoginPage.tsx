import { ArrowRight, Lock, User as UserIcon } from "lucide-react";
import { useState, type FormEvent } from "react";

import { useAuth } from "../auth/AuthContext";
import { ErrorAlert, Logo } from "../components/ui";

export function LoginPage() {
  const { signIn } = useAuth();
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);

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
          <span className="pill pill-mint">Cited answers</span>
          <span className="pill pill-coral">Audited access</span>
        </div>
      </section>

      <form className="login-card clay rise" onSubmit={submit}>
        <h2 style={{ fontSize: 28 }}>Welcome back</h2>
        <p className="muted" style={{ margin: "6px 0 26px", fontWeight: 650 }}>
          Sign in to your organization's memory.
        </p>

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
                autoFocus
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

          <button className="btn btn-primary" style={{ minHeight: 52, marginTop: 6 }} disabled={busy}>
            {busy ? <span className="spinner" style={{ borderTopColor: "#fff" }} /> : <>Sign in <ArrowRight size={18} /></>}
          </button>
        </div>
      </form>
    </div>
  );
}
