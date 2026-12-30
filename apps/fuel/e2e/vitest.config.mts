// apps/fuel에서 ../../packages/kor-travel-transport-admin/frontend/node_modules/.bin/vitest run --config e2e/vitest.config.mts
import { resolve } from "node:path";
import { defineConfig } from "vitest/config";

const web = resolve(
  import.meta.dirname,
  "../../../packages/kor-travel-transport-admin/frontend",
);
const deps = resolve(web, "node_modules");

// 별도 설치 없이 웹의 jsdom과 렌더러를 빌리고 앱과 React Query도 같은 React를 쓴다.
export default defineConfig({
  resolve: {
    alias: {
      "@web": web,
      "@": web,
      react: resolve(deps, "react"),
      "@testing-library/react": resolve(deps, "@testing-library/react"),
      zod: resolve(import.meta.dirname, "../node_modules/zod"),
    },
  },
  test: {
    include: ["e2e/**/*.test.tsx"],
    environment: "jsdom",
    maxWorkers: 1,
    server: { deps: { inline: [/@tanstack\/react-query/] } },
  },
});
