import "./lib/pageHold"; // before the router (see there)
import "@fontsource-variable/nunito";
import "@fontsource-variable/baloo-2";
import "./styles/theme.css";
import "./styles/components.css";
import "./styles/pages.css";
import "./styles/motion.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { tokens } from "./api/client";
import { App } from "./App";
import { CrashBoundary } from "./components/CrashPage";
import { resumeSession } from "./lib/prefetch";
import { applyTheme, storedTheme } from "./lib/theme";

// Paint in the cached theme (or the OS one) until the account's choice loads.
applyTheme(storedTheme());
// Resume the session now, not after the first render (14.21 first-load budget).
if (tokens.hasRefreshToken) void resumeSession();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <CrashBoundary>
      <App />
    </CrashBoundary>
  </StrictMode>,
);
