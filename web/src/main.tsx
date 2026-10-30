import "@fontsource-variable/nunito";
import "@fontsource-variable/baloo-2";
import "./styles/theme.css";
import "./styles/components.css";
import "./styles/pages.css";

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
