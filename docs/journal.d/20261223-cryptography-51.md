## 2026-12-23 — cryptography 51.0.1과 Common Python 1.11.0

- cryptography를 50.0.2에서 51.0.1로 올렸다(소유자 결정). Common Python 1.10.0은 51을 막아 1.11.0(`450f50ce`)으로 함께 올렸다. lock에서 바뀐 패키지는 이 둘뿐이다.
- 51의 `Fernet`은 `+`나 `/`가 든 표준 base64 키를 거절한다. 제품 코드는 `SecretCipher`만 쓰고, 1.11.0이 키를 바꿔 넘긴다. 50.0.2가 만든 고정 값을 두 가지 키 표기로
  설정 표에서 읽는 시험을 두었다.
- Common 1.11.0의 `list_backups` 예외와 YAML `<<` 중복 거절은 쓰는 곳이 없다. `list_backups`는 이름만 같은 앱 함수다.
- Dagster는 운영 호스트와 같은 1.13.24를 유지한다. Common 1.11.0의 webserver 진입점은 1.13.35만 받아, 공용 GraphQL schema를 만드는 두 시험에서만 그 버전 검사를 건너뛴다
  (`tests/shared_dagster.py`). Transport는 webserver를 띄우지 않는다.
- 다음: 공용 호스트가 1.13.35로 바뀌면 그 버전으로 올리고 이 예외를 지운다(DAGSTER-1-13-35).
- CI의 Common 고정 값은 이음 커밋 `607b8ae8`(태그 `bridge-py-1.11-crypto-51-ui-1.7.4`)이다. 앞 값 `8e981143`에 cryptography 51.0.1과 Common Python 1.11.0만 더했고 화면 묶음은 1.7.4다.
  화면 묶음을 올릴 때 정식 릴리스로 바꾼다.
