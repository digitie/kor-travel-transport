## 2026-12-22 — 90일 넘게 유가 자료에 없는 주유소 판정과 내보내기

- 소유자 결정에 따라 transport가 판정하고 PinVi가 숨긴다. 새 경로 `GET /v1/service/transport/fuel-stations/unobserved`만 더했고 기존 응답은
  그대로다. 규칙은 [서비스 내보내기 10절](architecture/service-exports.md#10-오래-나오지-않은-주유소-2026-12-22)에 있다.
- 운영 기록을 읽어 보니 성공한 유가 수집 138회 중 9회는 약 5,800곳만 모았다. 이런 회차와 수집이 없던 날은 세지 않는다.
- 전국을 다 모은 날이 아직 60일이라 배포 직후에는 `insufficient_history`가 나온다. 하루도 빠지지 않으면 2027-01-22 무렵부터 판정한다.
- 통과한 시험의 임시 폴더를 바로 지우게 했다(`tmp_path_retention_policy = "failed"`).
- 다음: PinVi가 이 경로를 읽어 숨김과 표시를 구현하고 2027-01-17 전에 배포한다.
