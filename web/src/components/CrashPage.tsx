import { Home, RotateCcw, TriangleAlert } from "lucide-react";
import { Component, type ErrorInfo, type ReactNode } from "react";

import { pageTitle } from "../lib/title";

/** What anyone sees when a page crashes (14.18): a plain message, a way home and a
 *  reload, never a blank screen. The error itself goes to the console only (it may
 *  hold meeting text, so it is never shown or sent anywhere). */
export class CrashBoundary extends Component<{ children: ReactNode }, { crashed: boolean }> {
  state = { crashed: false };

  static getDerivedStateFromError(): { crashed: boolean } {
    return { crashed: true };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error("Smriti crashed", error, info.componentStack);
  }

  render(): ReactNode {
    if (!this.state.crashed) return this.props.children;
    return <CrashPage />;
  }
}

export function CrashPage() {
  document.title = pageTitle("Something went wrong");
  const home = import.meta.env.BASE_URL || "/";
  return (
    <main className="crash-page" role="alert">
      <div className="clay crash-card">
        <span className="orb orb-danger crash-icon" aria-hidden="true">
          <TriangleAlert size={30} />
        </span>
        <h1>Something went wrong</h1>
        <p className="muted">This page stopped working. Nothing you saved is lost. Try again, or go back home.</p>
        <div className="row crash-actions">
          <button className="btn btn-primary" type="button" onClick={() => window.location.reload()}>
            <RotateCcw size={18} /> Try again
          </button>
          <a className="btn" href={home}>
            <Home size={18} /> Go to My Smriti
          </a>
        </div>
      </div>
    </main>
  );
}
