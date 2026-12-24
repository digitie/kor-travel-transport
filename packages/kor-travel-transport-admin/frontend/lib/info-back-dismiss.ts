"use client";

import { createContext } from "react";

/** 공개 유가 화면은 안내 풍선을 뒤로 가기로 닫는다(`app/public/fuel/layout.tsx`). 관리자 화면은 켜지 않는다. */
export const InfoBackDismiss = createContext(false);
