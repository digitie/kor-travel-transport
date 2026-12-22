## 2026-12-22 — Dagster 배포 구성에 공영주차장 수집 스위치를 넣고 override 교체를 검사

- `PUBLIC_PARKING_COLLECTION_ENABLED`는 backend에만 선언돼 있었다. 수집은 code-server가 하므로 이 구성으로 다시 만들면 켜 둔 수집이 꺼진다. `docker-compose.shared.yml`의 Dagster 환경에 넣었다.
- backend에 있는 수집 스위치가 code-server에도 같은 값으로 있는지 시험이 본다. 하나라도 빠지면 실패한다.
- `scripts/verify-transport-override.py --installed`를 더했다. 설치된 override와 새 구성을 비교해 서비스·mount·환경 변수가 사라지거나, mount의 종류·원본이 바뀌거나, 스위치(`*_ENABLED`, `ENABLE_*`)가 켜짐에서 꺼짐으로 바뀌면 이름만 적고 거절한다. 그 밖에 달라진 항목은 이름을 알리고 통과한다.
- `deploy-prod-remote.sh`도 파일을 덮기 전에 이것을 부른다. 지금은 상태 볼륨 검사가 먼저 멈춰 여기까지 오지 않는다.
- 런북에 override를 손으로 바꾸는 순서(비교, 환경 파일, 이미지, 백업, 교체, 다시 만들기, 되돌리기)를 적었다.
- heartbeat 상태 검사는 저장소 override에 이미 있어 바꾸지 않았다.
- 다음: 배포할 때 런북의 명령으로 확인한 뒤 서버 파일을 바꾸고 code-server를 다시 만든다. 서버에는 아직 아무것도 바꾸지 않았다.
