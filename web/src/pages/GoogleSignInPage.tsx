import { useEffect, useRef, useState } from "react";
import { Link, Navigate } from "react-router-dom";

import { useAuth } from "../auth/AuthContext";
import { ErrorAlert, Loading } from "../components/ui";
import { takeHandoff } from "../lib/signin";
import { usePageTitle } from "../lib/title";

/** Where Google's sign-in comes back to (/signin/google#handoff=…): trade the one-time
 *  code for Smriti's tokens, then go to My Smriti. */
export function GoogleSignInPage() {
  usePageTitle("Signing in");
  const { state, completeGoogle } = useAuth();
  const [error, setError] = useState<string>();
  const [done, setDone] = useState(false);
  const started = useRef(false);

  useEffect(() => {
    if (started.current) return; // StrictMode runs effects twice; the code works once
    started.current = true;
    const handoff = takeHandoff();
    if (!handoff) {
      setError("This sign-in link is incomplete. Please sign in again.");
      return;
    }
    completeGoogle(handoff).then(
      () => setDone(true),
      () => setError("That sign-in expired or was already used. Please sign in again."),
    );
  }, [completeGoogle]);

  if (done && state.status === "signed_in") {
    return <Navigate to="/" replace />;
  }
  return (
    <div style={{ display: "grid", placeItems: "center", minHeight: "100%", padding: 16 }}>
      <div className="clay card stack" style={{ maxWidth: 440, width: "100%" }}>
        {error ? (
          <>
            <ErrorAlert error={error} />
            <Link className="btn btn-primary" to="/" replace>
              Back to sign in
            </Link>
          </>
        ) : (
          <Loading label="Signing you in" />
        )}
      </div>
    </div>
  );
}
