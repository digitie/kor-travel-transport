## 2026-12-29 — Fuel Android 앱 링크 인증

- Fuel 모드에서만 /.well-known/assetlinks.json을 GET과 HEAD로 제공한다. 다른 인증 경로는 계속 차단한다.
- Node 26.15.1과 npm 12.2.3에서 proxy.test.ts 9건이 통과했다.
- 다음: fuel-web 배포 후 공개 HTTPS 응답과 Android 기기의 앱 연결을 확인한다.
