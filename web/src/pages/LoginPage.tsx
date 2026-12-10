import { ArrowRight, Lock, LogIn, User as UserIcon } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";

import * as api from "../api/endpoints";
import type { SignInProviders } from "../api/types";
import { useAuth } from "../auth/AuthContext";
import { AppFooter } from "../components/AppFooter";
import { BeforeAfter, FeatureAccordion } from "../components/SignInShowcase";
import { ErrorAlert, Logo } from "../components/ui";
import { signinErrorMessage, takeSigninError } from "../lib/signin";
import { usePageTitle } from "../lib/title";

/** Subtle parallax (14.20): the hero's background wave and text drift a little slower
 *  than the page while scrolling. Off with reduced motion (no listener at all). */
function useParallax() {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches)
      return;
    let frame = 0;
    const onScroll = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() =>
        el.style.setProperty("--py", String(Math.min(window.scrollY, 800))),
      );
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      window.removeEventListener("scroll", onScroll);
      cancelAnimationFrame(frame);
    };
  }, []);
  return ref;
}

/** The background wave behind the hero: decoration only, one slow loop on the sign-in
 *  page (the design guide's showpiece exception), stopped with reduced motion. */
function AmbientWave() {
  return (
    <div className="login-wave" aria-hidden="true">
      <svg viewBox="0 0 1200 160" preserveAspectRatio="none" focusable="false">
        <path d="M0 80 C100 30 200 30 300 80 S500 130 600 80 S800 30 900 80 S1100 130 1200 80" />
        <path d="M0 100 C100 60 200 60 300 100 S500 140 600 100 S800 60 900 100 S1100 140 1200 100" />
      </svg>
    </div>
  );
} // prettier-ignore

export function LoginPage() {
  usePageTitle("Sign in");
  const parallax = useParallax();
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
        {busy ? (
          <span
            className="spinner"
            style={google ? undefined : { borderTopColor: "var(--on-primary)" }}
          />
        ) : (
          <>
            Sign in <ArrowRight size={18} />
          </>
        )}
      </button>
    </div>
  );

  return (
    <div className="login" ref={parallax}>
      <AmbientWave />
      <header className="login-brand">
        <a
          href={import.meta.env.BASE_URL}
          className="login-home"
          aria-label="Smriti home"
        >
          <Logo size={44} />
          <span>Smriti</span>
        </a>
      </header>

      <section className="login-hero">
        <h1 className="login-title">
          Every meeting, <span className="gradient-text">remembered.</span>
        </h1>
        <p className="login-copy">
          Smriti transcribes your meetings in English, Hindi and Hinglish, then
          keeps the summary, decisions and action points, each with the lines it
          came from. On your own servers.
        </p>
      </section>

      <form className="login-card clay rise" onSubmit={submit}>
        <h2 style={{ fontSize: 28 }}>Welcome back</h2>
        <p className="muted" style={{ margin: "6px 0 26px", fontWeight: 650 }}>
          Sign in to your organization's memory.
        </p>

        <div className="stack">
          {googleError && (
            <ErrorAlert
              error={signinErrorMessage(googleError, domain ?? undefined)}
            />
          )}
          {google && (
            <>
              <a
                className="btn btn-primary"
                style={{ minHeight: 52 }}
                href={api.googleStartUrl()}
              >
                <LogIn size={18} /> Sign in with Google
              </a>
              <p
                className="faint"
                style={{ margin: 0, fontSize: 13.5, textAlign: "center" }}
              >
                {domain
                  ? `Use your Eko Google account (…@${domain}).`
                  : "Use your work Google account."}
              </p>
            </>
          )}
          {google && passwordOn && (
            <div
              className="faint"
              style={{ textAlign: "center", fontWeight: 700 }}
            >
              or
            </div>
          )}
          {passwordOn ? (
            passwordFields
          ) : (
            <details>
              <summary
                className="faint"
                style={{ cursor: "pointer", fontWeight: 700 }}
              >
                Emergency admin sign-in
              </summary>
              <p className="faint" style={{ fontSize: 13.5 }}>
                Only for the emergency admin account. Every use is recorded and
                shown to admins.
              </p>
              {passwordFields}
            </details>
          )}
        </div>
      </form>

      <section
        className="login-show"
        aria-label="What Smriti does with a meeting"
      >
        <BeforeAfter />
      </section>

      <section
        className="login-features"
        aria-labelledby="login-features-title"
      >
        <h2 id="login-features-title" className="login-features-title">
          What you get
        </h2>
        <FeatureAccordion />
      </section>

      <AppFooter
        version={providers?.version}
        release={providers?.release}
        supportEmail={providers?.support_email}
      />
    </div>
  );
}
