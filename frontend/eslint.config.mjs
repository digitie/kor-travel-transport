import nextPlugin from "@next/eslint-plugin-next";
import tseslint from "typescript-eslint";
import reactHooks from "eslint-plugin-react-hooks";
import jsxA11y from "eslint-plugin-jsx-a11y-x";

// ESLint 10을 지원하는 플러그인만 사용한다. React Compiler 적용은 별도 결정이다.
export default [
  { ignores: [".next/**", "coverage/**", "playwright-report/**", "test-results/**", "public/maplibre/**", "next-env.d.ts"] },
  ...tseslint.configs.recommended,
  jsxA11y.configs.recommended,
  {
    files: ["**/*.{js,jsx,ts,tsx}"],
    plugins: { "@next/next": nextPlugin, "react-hooks": reactHooks },
    rules: {
      ...nextPlugin.configs.recommended.rules,
      ...nextPlugin.configs["core-web-vitals"].rules,
      "react-hooks/rules-of-hooks": "error",
      "react-hooks/exhaustive-deps": "warn",
      // 이름을 붙인 스크롤 영역(`role="region"`)은 키보드로 밀 수 있게 초점을 받는다. 그 밖의 정적 요소는 계속 막는다.
      "jsx-a11y-x/no-noninteractive-tabindex": ["error", { tags: [], roles: ["tabpanel", "region"], allowExpressionValues: true }],
    },
    settings: { next: { rootDir: "." } },
  },
];
