// SPDX-License-Identifier: GPL-3.0-or-later
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test, vi } from "vitest";

import { metadata } from "@/app/page";
import PasswordPage from "@/app/password/page";
import { AdminShell } from "./admin-shell";
import { LoginForm } from "./login-form";

vi.mock("next/navigation", () => ({ usePathname: () => "/", useRouter: () => ({}) }));

test.each([
  ["로그인", <LoginForm key="login" nextPath="/" />],
  ["첫 비밀번호", <PasswordPage key="password" />],
  ["메뉴", <AdminShell key="shell"><p>본문</p></AdminShell>],
])("%s 화면은 교통의 색과 이름을 쓴다", (_, screen) => {
  expect([...renderToStaticMarkup(screen).matchAll(/data-kt-service="([^"]*)"/g)].map(match => match[1]))
    .toContain("transport");
  const html = renderToStaticMarkup(screen);
  expect(html).toContain(">교통<");
  expect(html).not.toContain("kor-travel-transport");
});

test("첫 화면의 문서 제목은 홈으로 시작한다", () => {
  expect(metadata.title).toEqual({ absolute: "홈 · kor-travel-transport admin" });
});
