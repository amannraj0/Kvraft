import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The production bundle is served by the Python BFF (same origin), so the
// browser only ever talks to "/api". No environment variables are read here:
// nothing secret can end up in the bundle.
export default defineConfig({
  plugins: [react()],
  envPrefix: "KVRAFT_PUBLIC_",
  build: {
    outDir: "../server/src/kvraft/dashboard/static",
    emptyOutDir: true,
    sourcemap: false,
    assetsInlineLimit: 0, // fonts/images as files: CSP has no data: for fonts
    target: "es2022",
  },
  server: {
    port: 5173,
    proxy: { "/api": { target: "http://127.0.0.1:8080", changeOrigin: false } },
  },
});
