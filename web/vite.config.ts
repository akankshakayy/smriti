/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

// The browser talks to /api on the Vite server, which proxies to the backend.
// No CORS setup needed, and the backend address stays in config (CLAUDE.md rule 7).
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "");
  const apiUrl = env.SMRITI_API_URL || "http://127.0.0.1:8000";
  return {
    // A deployment serves the app under a path (eko-deploy: /<project>/); VITE_BASE_PATH
    // sets it at build time, e.g. VITE_BASE_PATH=/smriti/ npm run build. Default: /.
    base: env.VITE_BASE_PATH || "/",
    plugins: [react()],
    server: {
      port: Number(env.WEB_PORT || 5173),
      proxy: {
        "/api": { target: apiUrl, changeOrigin: true, rewrite: (path) => path.replace(/^\/api/, "") },
      },
    },
    test: {
      environment: "jsdom",
      globals: true,
      setupFiles: ["./src/test/setup.ts"],
      // Keep stylesheet text for styles/contrast.test.ts (imported with ?raw).
      css: { include: [/\.css(\?|$)/] },
    },
  };
});
