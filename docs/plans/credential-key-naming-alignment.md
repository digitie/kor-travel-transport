# 자격증명 암호화 키 이름·위치 정렬(향후)

## 상태와 범위

2026-12-18 기록한 **향후 계획**이다. 코드·compose·운영 설정에 아직 적용하지 않았다.
선행 조건은 common 1.8.1 채택(PR #422) 머지·배포다. 이 계획은 그 뒤에 착수한다.
백로그 항목은 [tasks.md](../tasks.md)의 `CRED-KEY-NAMING-ALIGN-20261218`이다.

## 현재(#422 배포 뒤 기준)

- 앱은 `credential_key_env_name("TRANSPORT_")`(common 1.8.1 `kortravelcommon.secrets`)가 만드는
  `TRANSPORT_CREDENTIAL_ENCRYPTION_KEY`를 읽는다.
- odroid에서는 값이 `/opt/kor-travel-odroid/transport.env`에 있다. `/opt/kor-travel-odroid/bringup.sh`가
  `docker compose -p kor-travel-transport --env-file /opt/kor-travel-odroid/transport.env`로 넘긴다.
  서비스에는 `env_file`이 없으므로 compose `environment:`가 이 키를 명시적으로 전달해야 컨테이너에 닿는다.

## 다른 앱의 관례

| 앱 | 호스트 키 이름 | 호스트 파일 | 컨테이너 안 이름 |
| --- | --- | --- | --- |
| weather | `KOR_TRAVEL_WEATHER_CREDENTIAL_ENCRYPTION_KEY` | odroid 공용 `/opt/kor-travel-odroid/.env` | (착수 시 weather compose에서 확인) |
| concierge | `KOR_TRAVEL_CONCIERGE_CREDENTIAL_ENCRYPTION_KEY` | n150 Manager 루트 `/opt/kor-travel-docker-manager/.env` | Manager compose가 `KTC_CREDENTIAL_ENCRYPTION_KEY`로 매핑 |
| transport(현재) | `TRANSPORT_CREDENTIAL_ENCRYPTION_KEY` | 앱 전용 `/opt/kor-travel-odroid/transport.env` | (같은 이름) |

호스트 수준 관례는 **호스트 공용 배포 `.env`의 `KOR_TRAVEL_<APP>_CREDENTIAL_ENCRYPTION_KEY`**다. transport만 이름·파일이 다르다.

## 목표

- 호스트 키 이름 `KOR_TRAVEL_TRANSPORT_CREDENTIAL_ENCRYPTION_KEY`.
- 위치는 weather와 같은 파일 `/opt/kor-travel-odroid/.env`.
- compose가 이 호스트 값을 앱이 읽는 이름으로 전달한다.

### 컨테이너 안 이름 — 두 선택지

1. **컨테이너 안 이름 유지(concierge 방식, 권장)** — 앱은 계속 `TRANSPORT_CREDENTIAL_ENCRYPTION_KEY`
   (`credential_key_env_name("TRANSPORT_")`)를 읽고, compose `environment:`에서
   `TRANSPORT_CREDENTIAL_ENCRYPTION_KEY: ${KOR_TRAVEL_TRANSPORT_CREDENTIAL_ENCRYPTION_KEY:?...}`처럼 매핑한다.
   - 장점: 앱 코드·common 헬퍼의 접두사 규약(`TRANSPORT_` 설정 접두사)과 그대로 맞는다. 바뀌는 것은 배포 계층(호스트 이름·파일·compose)뿐이라
     코드 변경과 키 이전이 섞이지 않는다. concierge가 이미 같은 구조다.
   - 단점: 호스트 이름과 컨테이너 이름이 달라 운영자가 매핑을 한 번 알아야 한다(compose 참조 시험과 런북으로 고정).
2. **앱이 새 이름을 직접 읽기** — 앱 설정이 `KOR_TRAVEL_TRANSPORT_CREDENTIAL_ENCRYPTION_KEY`를 읽는다.
   - 장점: 호스트·컨테이너 이름이 같아 추적이 쉽다.
   - 단점: `credential_key_env_name("TRANSPORT_")` 규약에서 벗어나 접두사 없는 별도 이름을 코드에 박아야 하고, 앱 코드·시험·common 헬퍼 사용이
     함께 바뀐다. 이름 이전 기간의 양쪽 수용도 앱 코드 안에 들어간다.

**권장: 1번.** 관례가 요구하는 것은 *호스트 수준* 이름·파일의 통일이고, 컨테이너 안 이름은 앱의 설정 접두사 규약을 따르는 편이 단순하다.
1번이면 양쪽 수용(아래 이전 절차)도 compose 보간에서 처리할 수 있어 앱 코드가 바뀌지 않는다. 최종 결정은 착수 PR에서 소유자 확인을 받는다.

## 이전 절차(키 재생성 금지)

#422 배포 뒤 DB의 자격증명은 이 키로 암호화돼 있다. **키를 새로 만들지 않는다 — 같은 값을 옮긴다.**
새 값을 만들면 기존 암호문을 복호화할 수 없다.

1. **백업**: 바꾸기 전에 `/opt/kor-travel-odroid/.env`와 `/opt/kor-travel-odroid/transport.env`를 권한(0600 등)을 유지한 채
   타임스탬프 사본으로 백업한다.
2. **값 복사(출력 금지)**: `transport.env`의 값을 공용 `.env`에 `KOR_TRAVEL_TRANSPORT_CREDENTIAL_ENCRYPTION_KEY`로 옮긴다.
   값은 화면·로그·셸 history·PR·journal 어디에도 출력하지 않는다. 확인은 키 이름 존재와 두 값의 해시 일치(해시 자체도 남기지 않고 일치 여부만)로 한다.
3. **한 릴리스 동안 양쪽 수용**: 새 이름을 우선, 없으면 옛 이름으로 대체하고 경고한다.
   - 1번 선택 시: compose에서 `${KOR_TRAVEL_TRANSPORT_CREDENTIAL_ENCRYPTION_KEY:-${TRANSPORT_CREDENTIAL_ENCRYPTION_KEY}}` 형태로 대체하고,
     bringup.sh가 옛 이름만 있을 때 경고를 낸다(값은 출력하지 않음).
   - 2번 선택 시: 앱 설정이 새 이름 우선·옛 이름 대체, 옛 이름 사용 시 기동 로그에 경고(값 없이 이름만).
4. **bringup.sh·compose 전달 갱신**: bringup.sh가 공용 `.env`의 새 키가 compose에 닿도록 `--env-file` 구성을 정리한다
   (서비스에 `env_file`이 없으므로 compose `environment:` 전달이 반드시 있어야 한다). 두 파일을 함께 넘길 때의 우선순위를 확인한다.
5. **다음 릴리스에서 옛 이름 제거**: `transport.env`의 옛 키와 compose 대체 구문·경고를 지운다.
6. **함께 갱신할 것**: `.env.prod.example`, 배포 런북·docs, compose 참조 시험(키 이름·전달 존재 검사), bringup.sh.
7. **확인**: 재생성 뒤 컨테이너에 키 *이름*이 있는지(`printenv` 값 출력 금지 — 이름만), 저장된 provider 자격증명 하나가 복호화되는지
   (관리 화면의 "설정됨" 상태 등 값을 노출하지 않는 경로)로 확인한다.

## 열린 질문

- `transport.env`의 **다른 transport 설정**도 공용 odroid `.env`로 옮길까? — 아마 아니다. 이 계획은 암호화 키의 *이름·위치*만
  다른 앱과 맞춘다. 나머지 설정은 앱 전용 파일에 두는 편이 범위가 좁고 공용 파일의 다른 앱 영향이 없다. 착수 시 소유자 확인.
- 컨테이너 안 이름(1번 대 2번) 최종 선택.
