# 주차·도로·선박·휴게소 교통 정보 연동 경로

운영 API와 공개 교통 화면은 권한 및 지표 노출 경로가 다르다. 수집 이력은 이 저장소에서 소유하고 중앙 수집은 Manager가 담당한다.

| 경계 | 확인 위치 | 확인할 동작 |
|---|---|---|
| 소비 범위 | [kor-travel-common.lock.json](../kor-travel-common.lock.json) | 패키지 버전과 잠금 파일 경로를 대조한다. |
| API | [backend/app/main.py](../backend/app/main.py) | 잘못된 입력의 응답과 공개 필드, 관리자 권한을 확인한다. |
| 관리 화면 | [packages/kor-travel-transport-admin/frontend/app/layout.tsx](../packages/kor-travel-transport-admin/frontend/app/layout.tsx) | 세션 변경 후 이전 데이터가 남는지 확인한다. |
| 수집 | [backend/app/dagster/definitions.py](../backend/app/dagster/definitions.py) | 예약 상태와 실행 주체가 둘 이상 생기지 않는지 확인한다. |
| 검사 | [.github/workflows/common-adoption.yml](../.github/workflows/common-adoption.yml) | 공용 검사기의 고정 리비전과 이 저장소의 실제 검사 범위를 확인한다. |
