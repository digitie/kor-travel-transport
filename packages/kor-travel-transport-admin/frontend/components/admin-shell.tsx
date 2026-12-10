"use client";

import { AdminShell as CommonAdminShell } from "@kor-travel/ui/admin-shell";
import { AppMenu, type AppMenuLinkProps } from "@kor-travel/ui/app-menu";
import { LogOutIcon } from "lucide-react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import type { ReactNode } from "react";

import { NAV_GROUPS, getActiveAdminItem, getAdminPageHeading } from "@/components/admin-nav";
import { cn } from "@/lib/utils";

export { PageHeader } from "@/components/page-header";
export type { PageHeaderProps, AdminBreadcrumb } from "@/components/page-header";

// 공통 메뉴가 compact 상태의 접근성 이름·툴팁을 전달한다. Next Link는 이를 보존한다.
function AdminMenuLink(props: AppMenuLinkProps) {
  return <Link {...props} />;
}

const COMMON_MENU_GROUPS = NAV_GROUPS.map((group) => ({
  id: group.group ?? "root",
  label: group.group ?? undefined,
  items: group.items.map(({ href, label, icon: Icon }) => ({
    id: href,
    href,
    label,
    icon: <Icon aria-hidden="true" className="size-4" />,
  })),
}));

const SIDEBAR_COLLAPSED_KEY = "kor-travel-transport:sidebar-collapsed";

export function AdminShell({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const active = getActiveAdminItem(pathname);
  // 첫 서버 렌더도 페이지 PageHeader와 같은 정본(PAGE_HEADINGS)을 써서 hydration 뒤 제목·설명이 바뀌지 않는다.
  const heading = getAdminPageHeading(pathname);

  if (pathname === "/login") return <>{children}</>;

  return (
    <CommonAdminShell
      area="교통"
      title={heading?.title ?? active?.label ?? "관리"}
      description={heading?.description}
      navigationKey={pathname}
      collapsedStorageKey={SIDEBAR_COLLAPSED_KEY}
      labels={{ collapseRail: "좌측 메뉴 접기", expandRail: "좌측 메뉴 펼치기" }}
      testId="admin-shell"
      // 관리 화면 다듬기 규칙(app/admin-polish.css)은 이 클래스 아래에만 건다. 공개 유가 화면(/public)은 제외한다.
      className={pathname?.startsWith("/public") ? undefined : "ktt-admin"}
      mainId="main-content"
      mainClassName="px-6 py-6"
      menu={(
        <AppMenu
          groups={COMMON_MENU_GROUPS}
          activeItemId={active?.href ?? null}
          pathname={pathname}
          label="주요 메뉴"
          linkComponent={AdminMenuLink}
          testId="transport-common-menu"
        />
      )}
      brand={({ collapsed }) => (
        // 앱 설명 문구(옛 "kor-travel-transport admin" 워드마크)는 두지 않는다. 영역 이름만 둔다.
        <Link
          href="/"
          aria-label="교통 홈"
          className="flex min-w-0 items-baseline rounded-control text-text-primary no-underline hover:no-underline"
        >
          <span className="truncate text-md font-semibold tracking-tight">{collapsed ? "교" : "교통"}</span>
        </Link>
      )}
      railFooter={({ collapsed }) => <ButtonLogout collapsed={collapsed} />}
    >
      {children}
    </CommonAdminShell>
  );
}

function ButtonLogout({ collapsed = false }: { collapsed?: boolean }) {
  // 스크립트가 없어도 POST/303으로 로그아웃한다.
  return (
    <form action="/api/auth/logout" method="post">
      <button
        aria-label={collapsed ? "로그아웃" : undefined}
        className={cn(
          "relative flex h-control-sm pointer-coarse:h-11 w-full items-center gap-2.5 rounded-control px-3 text-xs font-medium whitespace-nowrap text-text-secondary hover:bg-surface-subtle hover:text-text-primary focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-focus",
          collapsed && "justify-center gap-0 px-0",
        )}
        title={collapsed ? "로그아웃" : undefined}
        type="submit"
      >
        <LogOutIcon aria-hidden="true" className="size-4 shrink-0 text-icon-default" />
        <span className={cn(collapsed && "sr-only")}>로그아웃</span>
      </button>
    </form>
  );
}
