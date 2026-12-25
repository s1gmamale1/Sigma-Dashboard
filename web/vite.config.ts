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
