## 2026-12-30 — 수집 재시도 센서 통합과 전기차 지도 상세 조작

- 실시간·휴게소 기본 정보·휴게소 음식 수집의 재시도 센서를 `transport_infra_retry` 하나로 합친다. 기본 상태는 `STOPPED`다. 각 작업의 실행 상한을 유지하며 한 번 평가할 때 한 건만 요청한다. 휴게소 메뉴 추천의 검색 도구 호출은 한 번으로 제한한다.
- 전기차 지도에서 다른 충전소를 선택하면 이전 상세를 밀던 동작을 취소한다. 재시도 영역에는 키보드 초점 테두리를 표시한다. 주유소 공유 주소를 만들고 읽을 때 같은 좌표 범위를 쓴다.
- 관리 표와 입력 칸, 운영 오류 목록의 재연결, 필드 채움률 직렬화에 공용 코드를 쓴다. CI 변경 경로와 시험 분할, 단일 플랫폼 이미지와 배포 전 실행 상태 검사도 공용 도구로 옮겼다.
- [Common #371](https://github.com/digitie/kor-travel-common/pull/371)과 [#372](https://github.com/digitie/kor-travel-common/pull/372)를 통합한 Python 1.19.0과 UI·tokens·toast 1.18.0을 채택했다. 제작 커밋은 `87faca4454f0f3561c6d56c869acbaf27477e60c`이고 중앙 정책과 카탈로그는 [Common #376](https://github.com/digitie/kor-travel-common/pull/376)의 `27b878aba72911037e67d093e4f17a7f1b2ff7be`에 고정했다.
- 운영 교체는 Manager를 먼저 반영한다. 3개 센서를 1개로 통합할 때 기존 실행·정지 상태를 보존한다. 원복할 때는 Transport의 `docs/runbooks/transport-retry-split.patch`로 분리한 후보를 사전 검증한다. 기존 e366a4b는 그대로 원복에 쓰지 않는다.
- WSL Ubuntu 26.04에서 `python3 -B ../common/tools/fragments.py --root . check`로 문서 조각을 검사했다(종료 코드 0).
- Ubuntu 26.04 WSL2 ext4에서 프론트엔드 단위 시험 1,372건과 의존성·타입·lint 검사를 통과했다. 관리 24건, EV 12건, Fuel 27건, MCP 19건으로 브라우저 고유 82건이 통과했다. backend 변경 범위 371건이 통과했다. 운영 재시도 센서 상태 검증은 배포 후에 한다.
- 유가 MCP의 타일 한 건만 실패했을 때 전체 장애로 표시하지 않는다. 정상 타일로 복구한 뒤에는 안내를 지운다. 기존 14건과 새 5건, 추가 반복 10회가 통과했다. 반복은 고유 시험 수에 포함하지 않았다.
