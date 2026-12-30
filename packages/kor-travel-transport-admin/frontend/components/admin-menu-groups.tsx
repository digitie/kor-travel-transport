import { adminHomeItem, buildAdminMenu } from "@kor-travel/ui/admin-menu";
import { KeyRound } from "lucide-react";
import type { AppMenuGroup } from "@kor-travel/ui/app-menu";

import { HOME_NAV, NAV_GROUPS, SECURITY_NAV, SYSTEM_NAV } from "@/components/admin-nav";

type NavLink = { href: string; label: string; icon: (typeof NAV_GROUPS)[number]["items"][number]["icon"] };
const menuItem = ({ href, label, icon: Icon }: NavLink) => ({ id: href, href, label, icon: <Icon aria-hidden="true" className="size-4" /> });
// 이름과 아이콘은 공용 메뉴가 채운다.
const standardItem = ({ href }: { href: string }) => ({ id: href, href });

const HOME = [adminHomeItem(standardItem(HOME_NAV))];
const DOMAIN_GROUPS: AppMenuGroup[] = NAV_GROUPS.map((group) => ({
  id: `domain-${group.section}`, label: group.group, items: group.items.map(menuItem),
}));
const SYSTEM = {
  settings: standardItem(SYSTEM_NAV.settings),
  apiCheck: standardItem(SYSTEM_NAV.apiCheck),
};

/** 공용 표준 순서(홈 → 도메인 → 수집 파이프라인 → 모니터링 → 앱 전용 링크(교통 운영 도구) → 시스템, common AC-1). */
export function transportMenuGroups(opsGroups: readonly AppMenuGroup[], canManageKeys = false): AppMenuGroup[] {
  // 운영 메뉴 조회 실패 안내는 ops 그룹이 아니므로 표준 순서 밖에서 시스템 앞에 둔다.
  const recovery = opsGroups.filter(group => group.id === "menu-recovery");
  const groups = buildAdminMenu({
    home: HOME, domains: DOMAIN_GROUPS,
    security: { audit: standardItem(SECURITY_NAV.audit), credentials: standardItem(SECURITY_NAV.credentials) },
    ops: opsGroups.filter(group => group.id !== "menu-recovery"), system: SYSTEM,
  });
  const security = groups.find(group => group.id === "admin-security");
  if (security && canManageKeys) {
    security.items = [...security.items, menuItem({ ...SECURITY_NAV.apiKeys, icon: KeyRound })];
  }
  if (recovery.length) groups.splice(groups.findIndex(group => group.id === "system"), 0, ...recovery);
  return groups;
}
