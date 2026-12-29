# Fuel Android

로그인 없이 공개 유가 지도를 연다. Pinvi의 Expo 58, React Native 0.88, MapLibre Native, VWorld 1.2 계열을 사용한다. 지도 버튼은 48dp, 아이콘 24dp, 카메라 이동 200ms, 조회 대기 240ms다. 현재 위치와 지도 종류는 왼쪽 아래, 통계는 오른쪽에 둔다.

| 흐름 | 구현 |
| --- | --- |
| 시작 | 앱을 쓰는 동안의 위치 권한만 요청한다. 허용하면 60초 이내·정확도 250m 이내의 최근 위치를 먼저 확인하고 고정밀 위치를 구독한다. 15초가 지나도 새 신호를 받으며 지도를 직접 이동한 뒤에는 자동으로 되돌리지 않는다. 거절, 시간 초과, 서비스 중지, 국내 범위 밖일 때는 용인시 수지구청 부근을 유지한다. 주유소 링크는 해당 지점을 우선한다. |
| 지도 | 기기 테마, 일반, 야간, 회색, 위성, 위성+지명. 지역 이동과 경계, 작은 브랜드 로고, 묶음 확대, 겹친 주유소 선택, 범위 가격 갱신. |
| 목록 | 5km 또는 넓은 화면 범위의 최저가순, 같은 가격은 가까운 순. 기준 유종과 지도 필터 선택, 목록 접기, 지도 중심 이동, 주소 공유. |
| 상세 | 제목이나 본문 맨 위에서 아래로 끌면 창을 내린다. 가격·등급·분포·이력, 전화, 길찾기, 주소 복사, 링크 공유, 수동 갱신. 웹이 공유하지 않는 유종은 주소 공유를 이용한다. |
| 통계 | 화면 범위, 지역별·고속도로별 현재가 및 이력. 기간과 지역을 담은 링크를 지원한다. |

## 실행과 검증

저장소 전체를 체크아웃한 Ubuntu-26.04 WSL ext4에서 이 디렉터리를 연다. Node 26, JDK 17 이상, Android SDK 37을 사용한다. 공개 웹과 동일한 유효한 브라우저용 키만 로컬 .env.local의 EXPO_PUBLIC_VWORLD_API_KEY에 제공한다. 클라이언트 번들에 포함되므로 서버 비밀키는 사용하지 않는다.

```sh
npm ci
npm run typecheck
npm test
npm run android
```

지도·통계·공유 규칙은 Metro와 TypeScript에서 ../../packages/kor-travel-transport-admin/frontend/lib를 직접 참조한다. 공개 HTTPS 경로만 사용한다. 필터와 지도 설정은 기기에 저장한다. 위치 권한은 앱 설정에서 해제할 수 있다.

## 배포

FUEL_SIGN_DIR은 체크아웃 밖의 보호된 서명 디렉터리(signing.p12, alias fuel, pass 파일), FUEL_OUTPUT_DIR은 ext4 출력 디렉터리로 지정하고 ./release.sh를 실행한다. 배포물은 인증서 검증을 통과한 Fuel.apk만 사용한다. 새 버전은 app.json의 versionCode를 올린다.

org.digitie.fuel과 웹 proxy.ts의 /.well-known/assetlinks.json 인증서가 같아야 한다. 앱 링크 대상은 https://fuel.digitie.mywire.org 의 /, /statistics, /public/fuel, /public/fuel/statistics다. API와 정적 파일은 제외한다.

```sh
adb shell pm verify-app-links --re-verify org.digitie.fuel
adb shell pm get-app-links org.digitie.fuel
adb shell am start -W -a android.intent.action.VIEW -c android.intent.category.BROWSABLE -d https://fuel.digitie.mywire.org/statistics
```

주유소와 통계 링크 모두 앱이 종료된 상태, 실행 중인 상태에서 점검한다. 웹에서 앱 열기를 끈 기기는 사용자 설정을 존중한다.
