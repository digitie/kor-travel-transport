import { adminUsername, createSessionValue } from "../lib/session";

/** 화면 진입 검사를 통과하는 세션 값. 시험 서버와 같은 `TRANSPORT_UI_SESSION_SECRET`으로 서명한다. */
export const adminSessionValue = () => createSessionValue(adminUsername());
