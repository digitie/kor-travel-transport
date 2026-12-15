// SPDX-License-Identifier: GPL-3.0-or-later
// SPDX-FileCopyrightText: 2026 Youn-sok Choi (digitie)
"use client";

import { AdminBrandLink, AdminLogoutButton, AdminShell as CommonAdminShell } from "@kor-travel/ui/admin-shell";
import { AppMenu } from "@kor-travel/ui/app-menu";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { Suspense, useLayoutEffect, useState, type ReactNode } from "react";

import { NAV_GROUPS, getActiveAdminItem, getAdminPageHeading } from "@/components/admin-nav";
import { activeOpsItem, opsQuery } from "./ops-menu";
import { AdminMenuLink, OpsMenuProvider, useOpsGroups } from "./ops-navigation";
import { notifyAdminLogout } from "@/lib/admin-logout";

export { PageHeader } from "@/components/page-header";
export type { PageHeaderProps, AdminBreadcrumb } from "@/components/page-header";

const [HOME_GROUP, ...DOMAIN_GROUPS] = NAV_GROUPS.map((group) => ({
  id: group.group ?? "root",
  label: group.group ?? undefined,
  items: group.items.map(({ href, label, icon: Icon }) => ({
    id: href,
    href,
    label,
    icon: <Icon aria-hidden="true" className="size-4" />,
  })),
}));

function AdminMenu({ pathname, view }: { pathname: string; view?: string | null }) {
  const groups = useOpsGroups();
  const selected = activeOpsItem(groups, pathname, view) ?? getActiveAdminItem(pathname)?.href;
  return <AppMenu selection="solid" groups={[HOME_GROUP, ...groups, ...DOMAIN_GROUPS]} activeItemId={selected ?? null}
    label="주요 메뉴" linkComponent={AdminMenuLink} testId="transport-common-menu" />;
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
        menu={<AdminMenu pathname={pathname} view={view} />}
        brand={({ collapsed }) => (
          <AdminBrandLink collapsed={collapsed} href="/" brand="교통" compact="교" ariaLabel="교통 홈" title="교통 홈"
            linkComponent={Link} className="text-text-primary" />
        )}
        railFooter={({ collapsed }) => (
          // 스크립트 없이도 POST/303으로 로그아웃한다. 제출 시 기존 세션 알림을 유지한다.
          <form action="/api/auth/logout" method="post" onSubmit={notifyAdminLogout}>
            <AdminLogoutButton type="submit" collapsed={collapsed}
              className="text-text-secondary hover:bg-surface-subtle hover:text-text-primary" />
          </form>
        )}
      >
        {children}
      </CommonAdminShell>
    </OpsMenuProvider>
  );
}
