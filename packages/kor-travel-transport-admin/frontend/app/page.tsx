import type { Metadata } from "next";

import { OperationsHome } from "@/components/operations-home";
import { PAGE_HEADINGS } from "@/components/admin-nav";

// 루트 레이아웃의 제목 틀은 같은 단계의 화면에 적용되지 않아 앱 이름까지 적는다.
export const metadata: Metadata = { title: { absolute: `${PAGE_HEADINGS["/"].title} · kor-travel-transport admin` } };

export default function HomePage() { return <OperationsHome />; }
