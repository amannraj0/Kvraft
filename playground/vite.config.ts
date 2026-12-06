import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Static site for Netlify. No environment variables are read, so nothing
// secret can be bundled; source maps are off.
export default defineConfig({
  plugins: [react()],
  envPrefix: "KVRAFT_PUBLIC_",
  worker: { format: "es" },
  build: { sourcemap: false, assetsInlineLimit: 0, target: "es2022" },
  // Same CSP as netlify.toml, so `npm run preview` proves the site works under it.
  preview: { headers: { "Content-Security-Policy": "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; worker-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'; upgrade-insecure-requests" } },
});
