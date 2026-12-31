// 전송·압축 시험 전용. 인증 이후의 동작만 검증한다. 실제 인증 경계는 parking-web.test.ts에서 검사한다.
vi.mock("@/lib/parking-auth.server", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/parking-auth.server")>(),
  checkParkingSession: async () => null,
}));
