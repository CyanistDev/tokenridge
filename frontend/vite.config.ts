import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import path from "node:path";
import license from "rollup-plugin-license";
import { defineConfig } from "vite";
import pkg from "./package.json" with { type: "json" };

// Licences the web page may bundle. A package under any other licence (or a package that changes
// its licence in a new version) stops the build, so it is noticed before it ships.
const ALLOWED_LICENCES = "(MIT OR ISC OR BSD-2-Clause OR BSD-3-Clause OR 0BSD OR Apache-2.0)";

// In development ("npm run dev") API calls are forwarded to the backend on port 8080.
export default defineConfig({
  plugins: [
    react(),
    tailwindcss(),
    // dist/third-party-licenses.txt: name, version, licence and licence text of every package in
    // the bundle (the notices MIT, ISC and BSD ask to ship with copies). Served at /third-party-licenses.txt.
    license({
      thirdParty: {
        output: path.join(import.meta.dirname, "dist", "third-party-licenses.txt"),
        allow: { test: ALLOWED_LICENCES, failOnUnlicensed: true, failOnViolation: true },
      },
    }),
  ],
  // Shown on the About page: the release number when the image build passes APP_VERSION, else package.json's.
  define: { __APP_VERSION__: JSON.stringify(process.env.APP_VERSION || pkg.version) },
  resolve: { alias: { "@": path.resolve(import.meta.dirname, "./src") } },
  server: { proxy: { "/api": "http://localhost:8085" } },
  // Libraries in their own file: it changes only when a library does, so after an app update browsers
  // keep it and download only the app's own code again.
  build: {
    chunkSizeWarningLimit: 1300,
    rolldownOptions: {
      output: { codeSplitting: { groups: [{ name: "vendor", test: /node_modules/ }] } },
    },
  },
});
