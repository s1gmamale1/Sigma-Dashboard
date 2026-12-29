/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import type { ProxyOptions } from "vite";

const apiTarget = process.env.VITE_API_TARGET ?? "http://127.0.0.1:8002";

const apiProxy: ProxyOptions = {
  target: apiTarget,
  changeOrigin: false,
  configure(proxy) {
    proxy.on("error", (_err, _req, res) => {
      if ("writeHead" in res && !res.headersSent) {
        res.writeHead(502, { "Content-Type": "application/json" });
        res.end(
          JSON.stringify({
            data: null,
            meta: null,
            error: { code: "bad_gateway", message: "Platform API is unreachable." },
          }),
        );
      }
    });
  },
};

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        /**
         * The framework in its own chunk.
         *
         * Lazy-loading the Documents tab took its 42 kB out of the entry chunk,
         * but the entry was already 503 kB at `wave6-fe`'s tip — the warning
         * predates W6 and no amount of route splitting answers it, because what
         * is left is the framework plus every screen the app boots with. So the
         * other half of Vite's own advice is taken: React, the router and the
         * query client are one chunk, which is the half of the bundle that
         * changes on a dependency bump rather than on a deploy, and caches
         * across releases instead of being re-downloaded with every one.
         *
         * React and React-DOM must stay in the **same** chunk — two copies of
         * React is the classic way to break hooks — so the test is a prefix of
         * the module path, not a per-package rule.
         */
        manualChunks(id: string) {
          if (!id.includes("node_modules")) return undefined;
          if (/node_modules\/(react|react-dom|scheduler|react-router|react-router-dom)\//.test(id)) {
            return "react-vendor";
          }
          if (/node_modules\/@tanstack\//.test(id)) return "query-vendor";
          return undefined;
        },
      },
    },
  },
  server: {
    port: 5174,
    proxy: {
      "/api": apiProxy,
    },
  },
  preview: {
    port: 4174,
    proxy: {
      "/api": apiProxy,
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: true,
  },
});
