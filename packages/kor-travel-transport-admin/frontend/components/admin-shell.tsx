// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
"use client";

import { AdminIdentity, type AdminIdentityRole } from "@kor-travel/ui/admin-identity";
import { AdminBrandLink, AdminLogoutButton, AdminShell as CommonAdminShell } from "@kor-travel/ui/admin-shell";
import { AppMenu } from "@kor-travel/ui/app-menu";
import { useOpsQuery } from "@kor-travel/ui/ops";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { Suspense, useLayoutEffect, useState, type ReactNode } from "react";

import { getActiveAdminItem, getAdminPageHeading } from "@/components/admin-nav";
import { transportMenuGroups } from "@/components/admin-menu-groups";
import { activeOpsItem, opsQuery } from "./ops-menu";
import { AdminMenuLink, OpsMenuProvider, useOpsGroups } from "./ops-navigation";
import { notifyAdminLogout } from "@/lib/admin-logout";

export { PageHeader } from "@/components/page-header";
export type { PageHeaderProps, AdminBreadcrumb } from "@/components/page-header";

function AdminMenu({ pathname, view }: { pathname: string; view?: string | null }) {
  const groups = useOpsGroups();
  const selected = activeOpsItem(groups, pathname, view) ?? getActiveAdminItem(pathname)?.href;
  return <AppMenu selection="solid" groups={transportMenuGroups(groups)} activeItemId={selected ?? null}
    label="주요 메뉴" linkComponent={AdminMenuLink} testId="transport-common-menu" />;
}

type Identity = { actor: string; roles: AdminIdentityRole[] };

async function readIdentity(signal: AbortSignal): Promise<Identity | null> {
  const response = await fetch("/api/admin/me", { cache: "no-store", signal });
  if (!response.ok) return null;
  const value = (await response.json()) as Identity;
  return Array.isArray(value?.roles) ? value : null;
}

// 검색 매개변수 구독만 경계 안에 두어 쿼리 이동에도 셸과 본문 노드를 유지한다.
function OpsQuery({ onChange }: { onChange: (query: string) => void }) {
  const query = useSearchParams().toString();
  useLayoutEffect(() => { onChange(query); }, [onChange, query]);
  return null;
}

const SIDEBAR_COLLAPSED_KEY = "kor-travel-transport:sidebar-collapsed";

export function AdminShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [query, setQuery] = useState<string | null>(null);
  const navigationKey = pathname === "/ops" ? (query === null ? null : "/ops?" + query) : pathname;
  const view = pathname === "/ops" ? opsQuery(query).view : null;
  const active = getActiveAdminItem(pathname);
  // 첫 서버 렌더도 페이지 PageHeader와 같은 정본(PAGE_HEADINGS)을 써서 hydration 뒤 제목·설명이 바뀌지 않는다.
  const heading = getAdminPageHeading(pathname);
  // rail 하단 계정·권한(common AC-6). 조회 실패면 표시하지 않는다(로그아웃은 그대로).
  const identity = useOpsQuery(["admin-me"], readIdentity, { enabled: pathname !== "/login" && !pathname?.startsWith("/public") }).data ?? null;

  if (pathname === "/login") return <>{children}</>;

  return (
    <OpsMenuProvider scope={navigationKey}>
      {pathname === "/ops" && <Suspense fallback={null}><OpsQuery onChange={setQuery} /></Suspense>}
      <CommonAdminShell
        area="교통"
        title={heading?.title ?? active?.label ?? "관리"}
        description={heading?.description}
        navigationKey={navigationKey ?? pathname}
        collapsedStorageKey={SIDEBAR_COLLAPSED_KEY}
        labels={{ collapseRail: "좌측 메뉴 접기", expandRail: "좌측 메뉴 펼치기" }}
        testId="admin-shell"
        // 관리 화면 다듬기 규칙(app/admin-polish.css)은 이 클래스 아래에만 건다. 공개 유가 화면(/public)은 제외한다.
        className={pathname?.startsWith("/public") ? undefined : "ktt-admin"}
        mainId="main-content"
        mainClassName="px-6 py-6"
        // Concierge식 브랜드 rail(common AC-7). rail 안에는 kt- 토큰만 쓴다.
        railTone="brand"
        menu={<AdminMenu pathname={pathname} view={view} />}
        brand={({ collapsed }) => (
          <AdminBrandLink collapsed={collapsed} href="/" brand="교통" compact="교" ariaLabel="교통 홈" title="교통 홈"
            linkComponent={Link} />
        )}
        railFooter={({ collapsed }) => (
          <>
            {identity ? <AdminIdentity name={identity.actor} roles={identity.roles} collapsed={collapsed} testId="admin-identity" /> : null}
            {/* 스크립트 없이도 POST/303으로 로그아웃한다. 제출 시 기존 세션 알림을 유지한다. */}
            <form action="/api/auth/logout" method="post" onSubmit={notifyAdminLogout}>
              <AdminLogoutButton type="submit" collapsed={collapsed} />
            </form>
          </>
        )}
      >
        {children}
      </CommonAdminShell>
    </OpsMenuProvider>
  );
}
