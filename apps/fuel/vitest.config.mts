import { defineConfig } from "vitest/config";
import { resolve } from "node:path";
const web = resolve(
  import.meta.dirname,
  "../../packages/kor-travel-transport-admin/frontend",
);
export default defineConfig({
  resolve: {
    alias: {
      "@web": web,
      "@": web,
      zod: resolve(import.meta.dirname, "node_modules/zod"),
    },
  },
  test: { include: ["src/**/*.test.ts"] },
});
