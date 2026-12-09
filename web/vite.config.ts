/// <reference types="vitest/config" />
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv, type Plugin } from "vite";

/** A short, stable hash (FNV-1a, two seeds) of a string. */
function shortHash(text: string): string {
  const one = (seed: number) => {
    let h = seed >>> 0;
    for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619) >>> 0;
    return h.toString(16).padStart(8, "0");
  };
  return one(2166136261) + one(0x9747b28c);
}

/** The build's version (14.17): a hash of the content-hashed file names, so it changes
 *  exactly when the app's code does. Written into index.html (<meta name="smriti-build">,
 *  what the running app is) and version.json (what the server serves, given by /about);
 *  the app offers a reload when they differ. */
function buildVersion(): Plugin {
  return {
    name: "smriti-build-version",
    apply: "build",
    generateBundle: {
      order: "post",
      handler(_options, bundle) {
        const names = Object.keys(bundle).filter((n) => n !== "index.html").sort();
        const build = shortHash(names.join("\n"));
        const page = bundle["index.html"];
        if (page?.type === "asset" && typeof page.source === "string") {
          page.source = page.source.replace("<head>", `<head>\n    <meta name="smriti-build" content="${build}">`);
        }
        this.emitFile({ type: "asset", fileName: "version.json", source: JSON.stringify({ build }) + "\n" });
      },
    },
  };
}

// The browser talks to /api on the Vite server, which proxies to the backend.
// No CORS setup needed, and the backend address stays in config (CLAUDE.md rule 7).
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "");
  const apiUrl = env.SMRITI_API_URL || "http://127.0.0.1:8000";
  return {
    // A deployment serves the app under a path (eko-deploy: /<project>/); VITE_BASE_PATH
    // sets it at build time, e.g. VITE_BASE_PATH=/smriti/ npm run build. Default: /.
    base: env.VITE_BASE_PATH || "/",
    plugins: [
      react(),
      buildVersion(),
      {
        // The sign-in link preview's image needs an absolute URL (14.18): the site's
        // origin (VITE_SITE_ORIGIN, set by the deployment) before the base path. Unset
        // (development): a path only.
        name: "smriti-site-origin",
        transformIndexHtml: (html: string) => html.replaceAll("__SITE_ORIGIN__", env.VITE_SITE_ORIGIN || ""),
      },
    ],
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
