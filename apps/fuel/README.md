# Fuel Android

Google 계정으로 로그인한 뒤 유가 지도를 연다. Pinvi의 Expo 58, React Native 0.88, MapLibre Native, VWorld 1.2 계열을 사용한다. 지도 버튼은 48dp, 아이콘 24dp, 카메라 이동 200ms, 조회 대기 240ms다. 현재 위치와 지도 종류는 왼쪽 아래, 통계는 오른쪽에 둔다.

| 흐름 | 구현 |
| --- | --- |
| 시작 | 인증 후 앱을 쓰는 동안의 위치 권한만 요청한다. 허용하면 60초 이내·정확도 250m 이내의 최근 위치를 먼저 확인하고 고정밀 위치를 구독한다. 15초가 지나도 새 신호를 받으며 지도를 직접 이동한 뒤에는 자동으로 되돌리지 않는다. 거절, 시간 초과, 서비스 중지, 국내 범위 밖일 때는 용인시 수지구청 부근을 유지한다. 주유소 링크는 해당 지점을 우선한다. |
| 지도 | 기기 테마, 일반, 야간, 회색, 위성, 위성+지명. 지역 이동과 경계, 작은 브랜드 로고, 묶음 확대, 겹친 주유소 선택, 범위 가격 갱신. |
| 목록 | 5km 또는 넓은 화면 범위의 최저가순, 같은 가격은 가까운 순. 기준 유종과 지도 필터 선택, 목록 접기, 지도 중심 이동, 주소 공유. |
| 상세 | 제목이나 본문 맨 위에서 아래로 끌면 창을 내린다. 가격·등급·분포·이력, 전화, 길찾기, 주소 복사, 링크 공유, 수동 갱신. 웹이 공유하지 않는 유종은 주소 공유를 이용한다. |
| 내 차 | 허용한 계정에서만 지도 위에 단추가 보인다. 주행 가능 거리와 경고등, 누적 주행 거리를 기준 시각과 함께 보인다. 유종을 고른 적이 없으면 내 차의 기름 종류로 시작한다. 주유 경고등이 켜지면 단추 색을 바꾸고 목록 위에 카드를 둔다. 켜는 방법은 [runbook](../../docs/runbooks/my-car.md)에 있다. |
| 통계 | 화면 범위, 지역별·고속도로별 현재가 및 이력. 기간과 지역을 담은 링크를 지원한다. |

## 로그인과 데이터 접근

- 세션은 앱을 새로 켤 때 한 번 확인한다. 다른 앱에 다녀올 때는 다시 묻지 않고 보던 지도와 창, 읽은 자료를 그대로 둔다. 그 뒤에 로그인이 끝난 것은 평소 요청이 받는 401로 안다.
- 뒤에 있는 동안에는 새 조회를 시작하지 않는다. 돌아오면 화면에 보이는 자료 가운데 30초가 지난 것만 다시 읽고, 답이 올 때까지와 실패한 뒤에도 보던 값을 둔다.
- 뒤로 갈 때 보던 지도 위치와 창을 기기에 적는다. 메모리가 모자라 앱이 꺼졌다가 30분 안에 다시 켜지면 그 자리를 연다. 링크로 켰던 앱이면 그 링크를 연다. 로그아웃하거나 로그인이 끝나면 지운다.
- 인증 전에는 지도·검색·상세·통계와 위치 권한 요청을 시작하지 않는다. 인증 중 받은 주유소·통계 링크는 마지막으로 확인한 경로와 매개변수만 메모리에 보관한다.
- Android Credential Manager로 Google 계정을 선택한다. native-start에서 받은 일회용 nonce를 사용하며 native-exchange에서 서버가 검증한다. 기기 미지원 또는 구버전 서버인 경우에만 시스템 브라우저로 돌아간다. 취소나 교환 실패 시에는 브라우저를 열지 않는다. 인증 API는 `https://fuel-api.digitie.mywire.org/map-auth/fuel-android/` 아래의 `native-start`, `native-exchange`, `start`, `exchange`, `session`, `logout`만 쓴다. `digitie-fuel://oauth` 콜백은 진행 중인 로그인에만 적용한다. 프로세스가 종료되면 PKCE 검증 문자열이 사라지므로 로그인을 다시 시작한다.
- 로그인 상태 유지(기본 선택)는 Android SecureStore에 토큰을 저장하며 서버 유효기간은 30일이다. 해제하면 메모리에만 보관하며 최대 12시간이다. 로그인 취소 시 자동 재시도하지 않는다. 왼쪽 아래 로그아웃과 인증 만료(401)는 위치 구독과 데이터 요청을 중단하고 로그인 화면으로 돌아간다.
- 유가 조회와 최저가 검색은 `https://fuel-api.digitie.mywire.org/v1/transport/fuel/`에 Android Bearer만 전달한다. 리디렉션과 쿠키를 허용하지 않는다. 공유 링크에는 기존 웹 주소를 쓴다.
- 내 차는 `https://fuel-api.digitie.mywire.org/v1/my-car/fuel-android`에 Android Bearer만 전달한다. 현대자동차 로그인은 시스템 브라우저에서 하고 `digitie-fuel://car`로 돌아온다. 돌아온 값은 로그인 확인이 끝날 때까지 메모리에만 두며, 연결을 시작한 계정이 아니면 서버가 받지 않는다.
- 수동 가격 갱신은 지도 범위와 개별 주유소 모두 기존 웹 BFF의 고정 경로 `POST https://fuel.digitie.mywire.org/api/public/fuel/refresh`만 쓴다. 이 요청에만 웹 출처를 Origin으로 지정하고 Android Bearer로 인증한다. 쿠키와 리디렉션을 차단하며 앱에 수집용 내부 키를 보관하지 않는다.
- 로컬 시험에서는 네트워크·브라우저·보안 저장소·위치를 모의한다. 실기기에서는 브라우저 취소 후 재시도, 유지 선택별 재시작, 인증 중 수신한 링크, 로그아웃 뒤 위치 구독 해제를 별도 확인한다.

## 실행과 검증

저장소 전체를 체크아웃한 Ubuntu-26.04 WSL ext4에서 이 디렉터리를 연다. Node 26, JDK 17 이상, Android SDK 37을 사용한다. 공개 웹과 동일한 유효한 브라우저용 키만 로컬 .env.local의 EXPO_PUBLIC_VWORLD_API_KEY에 제공한다. 클라이언트 번들에 포함되므로 서버 비밀키는 사용하지 않는다.

```sh
npm ci
npm run typecheck
npm test
npm run android
```

지도·통계·공유 규칙은 Metro와 TypeScript에서 ../../packages/kor-travel-transport-admin/frontend/lib를 직접 참조한다. 유가 데이터는 전용 HTTPS 게이트웨이에서 조회한다. 필터와 지도 설정은 기기에 저장한다. 위치 권한은 앱 설정에서 해제할 수 있다.

## Android 패키지와 로컬 설정

Android 패키지 이름은 `org.digitie.fuel`다. `app.json`의 `expo.android.package`에서 Expo가 Gradle의 `applicationId`·`namespace`와 Kotlin 진입점의 패키지를 생성한다. 생성한 `android/`는 커밋하지 않는다. 기존 네이티브 프로젝트가 남아 있다면 직접 수정한 내용을 먼저 보존하고 깨끗한 작업 사본에서 다음과 같이 확인한다.

```sh
npx --no-install expo prebuild --platform android --no-install
node scripts/check-android-package.mjs
```

기존 `fuel.digitie.org` 설치본과는 서명 인증서가 같아도 서로 다른 앱이다. 새 앱을 설치해도 기존 앱은 업데이트되지 않고 두 앱이 함께 남을 수 있다. 위치 권한과 필터·지도 설정은 자동 이전되지 않는다. 두 앱이 같은 링크와 `digitie-fuel` 스킴을 처리할 수 있으므로 전환 시 기본 앱 설정과 링크 열기를 확인한다.

Firebase Android 클라이언트 파일을 보관할 로컬 경로는 저장소 루트 기준 `apps/fuel/google-services.json`이다. 해당 파일과 중복 다운로드본은 Git·Docker·EAS에서 제외한다. 내용은 공유하거나 로그에 남기지 않는다. 현재 Expo 설정은 이 파일을 사용하지 않는다. Google 로그인은 서버의 웹 클라이언트 ID와 앱 패키지·서명 등록을 사용한다. Firebase 파일은 필요하지 않다.

## 배포

FUEL_SIGN_DIR은 체크아웃 밖의 보호된 서명 디렉터리(signing.p12, alias fuel, pass 파일), FUEL_OUTPUT_DIR은 ext4 출력 디렉터리로 지정하고 ./release.sh를 실행한다. 배포물은 인증서 검증을 통과한 Fuel.apk만 사용한다. 새 버전은 app.json의 versionCode를 올린다.

Fuel 웹의 `/.well-known/assetlinks.json`은 `org.digitie.fuel`와 기존 릴리스 인증서의 SHA-256 지문을 연결한다. 웹 반영 후 기존 패키지의 재검증은 실패할 수 있다. 새 패키지의 자동 연결도 웹 반영과 기기 재검증이 끝난 뒤 확인한다. 앱 링크 대상은 https://fuel.digitie.mywire.org 의 /, /statistics, /public/fuel, /public/fuel/statistics다. API와 정적 파일은 제외한다.

```sh
adb shell pm verify-app-links --re-verify org.digitie.fuel
adb shell pm get-app-links org.digitie.fuel
adb shell am start -W -a android.intent.action.VIEW -c android.intent.category.BROWSABLE -d https://fuel.digitie.mywire.org/statistics
```

주유소와 통계 링크 모두 앱이 종료된 상태, 실행 중인 상태에서 점검한다. 웹에서 앱 열기를 끈 기기는 사용자 설정을 존중한다.
