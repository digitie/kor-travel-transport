# 돌발 응답 잘림(INCIDENT-RESPONSE-TRUNCATION) — Codex 인계 가이드

상태: **조사만 했다. 수정은 Codex 몫이다.** 2026-12-12 Claude가 운영(odroid, 읽기 전용)에서 근거를 모았다.
관련: [PR #383](https://github.com/digitie/kor-travel-transport/pull/383)(돌발 identity 재설계, INCIDENT-IDENTITY-SERIESNM —
이것도 Codex에 인계됨). 두 작업은 같은 파일(`backend/app/services/transport_collection.py`)의 돌발 경로를 고치므로 **#383을 먼저
병합하거나 한 브랜치에서 함께** 다룬다.

## 1. 문제

KREX 실시간 문자정보(`/openapi/burstInfo/realTimeSms`, python-krex-api `traffic.incident`) 응답 가운데 일부가 평소 집합(그 시각
200~385건)보다 훨씬 작은 **97·100건(가끔 197·200건)** 으로 온다. 우리 수집은 이것을 완결 응답으로 받아 성공 처리한다. 그 결과:

- 그 주기의 활성 집합 = 짧은 응답뿐이다. `last_success_at`이 그 수집 시각으로 바뀌고, service export
  `/v1/service/exports/highway-incidents/active`는 `collected_at >= last_success_at` 행만 내므로 **응답에 없던 사건 약 120~260건이
  한 주기(5~10분) 동안 사라졌다가 다음 주기에 다시 나타난다.** 소비자(Map)는 사라짐을 해소로 읽는다.
- 현재 identity가 `series:{seriesNM}`(응답 안 순번)이라 짧은 응답은 `series:1..97`을 다른 사건에 다시 매겨 상태 "변경" 이력 행도
  만든다(#383이 identity를 고치면 이 부작용은 사라지지만 **사라짐/재등장은 남는다**).

## 2. 숫자(운영, 2026-11-28 ~ 2026-12-12 KST, 14일)

| 항목 | 값 |
| --- | --- |
| 돌발 원천 응답(raw) | 성공(status 200) 2,202건 · 실패(status 0) 102건 |
| 수집 간격 | 대개 5~12분(최빈 10분) |
| 성공 응답 건수 분포 | 최소 92 · 5% 100 · 10% 113 · 중앙 245 · 최대 385 (요일·시간에 따라 실제 집합 크기가 100~385로 달라진다) |
| **잘림으로 판정한 응답**(앞뒤 각 6개 응답 중앙값의 60% 미만) | **79건 / 2,202 = 3.6%**(최근 7일 45/1,107 = 4.1%, 앞뒤 중앙값 ≥ 250인 구간만 54/1,122 = 4.8% → 약 21~25회에 1번) |
| 잘린 응답의 건수 | 97(34) · 100(33) · 99(6) · 98(3) · 200(2) · 197(1) — **79건 모두 100의 배수 바로 아래·같은 값** |
| 연속 길이 | 1주기 69회, 2주기 연속 5회(그 다음 주기에는 원래 크기로 돌아온다) |
| 시간대(KST) | 뚜렷한 편중 없음(0~23시에 고루, 10·15시 각 8건이 최다) |
| 날짜 | 2026-11-30 0건 ~ 2026-12-11 9건, 하루 2~9건 |
| 같은 기간 돌발 실패 문구 | `traffic.incident changed total_count while paging` **53**, `empty incident set after one re-fetch (complete=True)` 23, `pagination ended early: expected 209, received 99` / `expected 324, received 198` / `expected 165·314, received 0` 각 1, 시간 초과·DNS 등 |

사용자 관찰("10번에 1번 정도, 300~385 대신 94~100")과 방향은 같다. 엄격 판정으로는 평균 약 4%, 큰 집합 구간에서 약 5%다(이웃 중앙값
기준이라 집합이 원래 작은 주말·새벽의 100건대 응답은 세지 않았다).

### 잘린 응답의 내용(표본 8건)

내용 해시(`발생일+시각+문구+노선+방향`)로 앞·뒤 응답과 비교했다.

| 잘린 응답 id | 건수 | 앞 응답 건수 | 앞 응답에 있는 행 | 뒤 응답에 있는 행 | 같은 위치(순서) | `seriesNM` 범위 |
| --- | --- | --- | --- | --- | --- | --- |
| 141651 | 97 | 217 | 89 | 92 | 0 | 1..97 |
| 140494 | 97 | 297 | 96 | 91 | 16 | 1..97 |
| 139893 | 97 | 309 | 93 | 97 | 1 | 1..97 |
| 139807 | 100 | 353 | 97 | 97 | 0 | 1..100 |
| 139117 | 100 | 352 | 97 | 100 | 0 | 1..100 |
| 139104 | 200 | 358 | 196 | 198 | 0 | 1..200 |
| 138906 | 200 | 360 | 192 | 190 | 14 | 1..200 |
| 135974 | 100 | 197 | 57 | 100 | 14 | 1..100 |

- 잘린 응답의 행은 **거의 모두 앞/뒤 정상 응답에 있는 실제 사건**이다(부분 집합).
- 그러나 **정상 응답의 앞 N행(위치 접두사)이 아니다** — 같은 위치에 같은 행이 오는 경우가 0~16건뿐이다.
- `seriesNM`은 **1..N으로 끊김 없이 다시 매겨져 있다.** 제공기관이 N행짜리 목록을 만들어 번호를 붙인 것이지, 우리가 큰 목록의
  일부를 읽다 멈춘 모양이 아니다.
- 일부 잘린 응답은 오래된 장기 공사(2023~2025 발생)를 빼고 최근 것만 담는다(`발생일` 하한 2026.05.21·2026.05.31 등) — 제공기관
  쪽에서 어떤 기준으로 상위 N행을 고른 것으로 보인다.

### 저장되지 않아 확인하지 못한 것

`raw_api_responses.body_text`에는 우리가 만든 `{"items": [...], "_collection_guard": {"scope_key", "item_count"}}`만 남는다.
**제공기관 봉투(`count`·`pageNo`·`numOfRows`)·페이지 수·HTTP 상태·조회 시간은 저장되지 않는다.** 그래서 잘린 응답의 `count`가 N이었는지
(우리 페이지 루프가 완결로 판정한 근거)는 코드 경로로 추론했다(§4). 수정 때 이 메타데이터를 남기는 것을 권한다(§6-B).

## 3. 근거 조회(읽기 전용, 운영에서 그대로 실행 가능)

운영 DB는 `kor_travel_transport`(공용 컨테이너 `kor-travel-shared-postgres`, 포트 11000, `default_transaction_read_only=on`,
`statement_timeout` 30초). raw 본문은 14일에 약 412 MB라 **한 번에 JSON으로 풀면 30초를 넘는다** — 하루씩 나누고 `item_count`는 본문
끝에서 정규식으로 뽑는다.

```sql
-- (1) 하루치 응답 건수(하루씩 :d = 0..14 바꿔 실행)
SELECT id, collection_run_id, received_at, status_code,
       substring(right(body_text, 300) from '"item_count": ?([0-9]+)')::int AS n
FROM raw_api_responses
WHERE source = 'krex_traffic_incident'
  AND received_at >= date_trunc('day', now()) - make_interval(days => :d)
  AND received_at <  date_trunc('day', now()) - make_interval(days => :d) + interval '1 day'
ORDER BY received_at;

-- (2) 짧은 응답의 정확한 건수 분포(14일 — 30초 근처, 필요하면 7일로)
SELECT substring(right(body_text, 300) from '"item_count": ?([0-9]+)')::int AS n, count(*)
FROM raw_api_responses
WHERE source = 'krex_traffic_incident' AND status_code = 200
  AND received_at > now() - interval '14 days'
GROUP BY 1 HAVING substring(right(body_text, 300) from '"item_count": ?([0-9]+)')::int < 200
ORDER BY 1;

-- (3) 돌발 실패 문구(14일)
SELECT left(coalesce(parse_error, body_text), 160) AS msg, count(*), max(received_at)
FROM raw_api_responses
WHERE source = 'krex_traffic_incident' AND status_code <> 200
  AND received_at > now() - interval '14 days'
GROUP BY 1 ORDER BY 2 DESC;

-- (4) 잘린 응답 하나(:dip)와 앞(:prev)·뒤(:next) 응답의 행 비교
WITH e AS (
  SELECT r.id, x.ord,
         md5(coalesce(x.v->>'occurred_date','') || coalesce(x.v->>'occurred_time','') ||
             coalesce(x.v->>'message','') || coalesce(x.v->>'route_no','') || coalesce(x.v->>'direction','')) AS k,
         (x.v->>'series_no')::int AS s, x.v->>'occurred_date' AS od
  FROM raw_api_responses r,
       json_array_elements(r.body_text::json->'items') WITH ORDINALITY x(v, ord)
  WHERE r.id IN (:prev, :dip, :next)
), pp AS (SELECT * FROM e WHERE id = :prev),
   dd AS (SELECT * FROM e WHERE id = :dip),
   nn AS (SELECT * FROM e WHERE id = :next)
SELECT (SELECT count(*) FROM dd) AS dip_n, (SELECT count(*) FROM pp) AS prev_n,
       (SELECT count(*) FROM dd WHERE k IN (SELECT k FROM pp)) AS dip_in_prev,
       (SELECT count(*) FROM dd WHERE k IN (SELECT k FROM nn)) AS dip_in_next,
       (SELECT count(*) FROM dd JOIN pp USING (k) WHERE dd.ord = pp.ord) AS same_position_prev,
       (SELECT min(s) || '..' || max(s) FROM dd) AS dip_series,
       (SELECT min(od) || '..' || max(od) FROM dd) AS dip_dates;
```

잘림 판정(앞뒤 6개 응답 중앙값의 60% 미만)은 (1)의 결과를 내려받아 계산했다. SQL로 하려면 (1)에 window
`percentile_cont`를 쓸 수 없으니(집계 window 아님) `lag`/`lead` 몇 개의 최소값과 비교하는 근사로 충분하다:
`n < 0.6 * least(lag(n) over w, lead(n) over w)`(같은 14일에 68건 — 결론 같음).

## 4. 코드 경로(main `cab84f4e` 기준)

| 위치 | 내용 |
| --- | --- |
| `backend/app/services/transport_collection.py:81` | `KREX_PAGE_SIZE = 1000` — 돌발을 `numOfRows=1000`으로 요청한다. |
| `transport_collection.py:517-523` | 돌발 조회: `_collect_krex_pages(lambda page_no: krex.traffic.incident(num_of_rows=1000, page_no=page_no))`, 끝까지 읽으면 `complete_sources`에 넣는다. |
| `transport_collection.py:2212-2253` | `_collect_krex_pages`: 첫 페이지의 `total_count`(=응답 `count`)를 기대값으로 두고, 모은 행이 그 값에 닿을 때까지 다음 페이지를 읽는다. 중간에 `count`가 바뀌면 `changed total_count while paging`, 빈 페이지면 `pagination ended early`. **`count`가 있으면 우리 쪽 조기 종료 경로는 없다.** |
| python-krex-api `c5b3160` `src/krex/client.py:384-410`, `:865-895` | `traffic.incident` → `/openapi/burstInfo/realTimeSms`; `_validate_realtime_sms_page`가 `realTimeSMSList`와 음이 아닌 `count`를 요구하고 `len(items) <= count`만 검사한다. `src/krex/_http.py` `_normalize_ex_payload`가 `count`(없으면 `totalCount`)를 `total_count`로 쓴다. `_parse_page`는 해석 못 한 행을 조용히 뺀다(전부 실패일 때만 예외). |
| `transport_collection.py:90` | `HIGHWAY_ABNORMAL_DROP_FACTOR = 4` — 직전 성공 건수의 **25% 미만**일 때만 의심한다. |
| `transport_collection.py:1249-1250` | `_highway_result_suspicious`: `len(result) * 4 < baseline`. **97×4 = 388 > 385(14일 최대)** 라 잘린 응답은 한 번도 의심 대상이 되지 않았다. |
| `transport_collection.py:1211-1246` | `_highway_success_count`: 기준값 = 직전 성공 raw의 `item_count`. 잘린 응답 다음 주기에는 기준이 97이 된다. |
| `transport_collection.py:1283-1356` | `_confirm_highway_payload`: 의심이면 한 번 재조회. 돌발은 두 응답 모두 완결이고 **건수가 같으면 받아들인다**(`confirmed`) — 감소 판정 기준을 좁혀도 같은 잘린 크기가 두 번 오면 통과하는 점에 주의. |
| `transport_collection.py:1358-1393` | `_collect_highway_source`: raw 저장(`items` + `_collection_guard.item_count`만, 봉투 없음). |
| `transport_collection.py:1747-1836` | `_store_incidents`: 응답에 있는 identity만 `collected_at`을 올리고, 끝에 `state.last_success_at = collected_at`. 응답에 없던 사건은 건드리지 않지만 export 기준 시각보다 `collected_at`이 오래돼 활성 집합에서 빠진다. |
| `transport_collection.py:2365-2377` | `_incident_identity`: `series:{seriesNM}` 우선(#383이 바꾸는 곳). |
| `backend/app/service_exports.py:351-392` (`:379`) | 활성 집합 = `collected_at >= last_success_at`. 30분 넘게 성공 없음·`last_error`면 503. 사라진 사건의 유예(grace) 없음. |

## 5. 가설(근거 순)

1. **제공기관이 잘린 스냅샷을 완결처럼 준다 — 가장 유력.**
   - 찬성: 잘린 크기가 79건 모두 97~100·197~200(100행 단위 경계). `seriesNM`이 1..N으로 다시 매겨져 있다(제공기관이 그 크기의 목록을
     만들었다는 뜻). 행은 실제 사건의 부분 집합이지만 정상 응답의 위치 접두사가 아니다. 1~2주기 뒤 저절로 회복한다. 시간대 편중이 없다.
     같은 기간 `changed total_count while paging`(53)·`ended early expected 324, received 198` 같은 100행 단위의 다른 증상이 함께 있다 —
     제공기관이 목록을 100행 덩어리로 만드는 도중의 상태를 내보내는 것으로 보인다.
   - 반대: 봉투(`count`)를 저장하지 않아 "count = N"을 직접 보지 못했다(코드상 그 외에는 성공할 수 없다 — 아래 2·4).
2. **제공기관이 가끔 `numOfRows`를 무시하고 100행 페이지를 주고, `count`도 그 페이지 기준으로 준다.**
   - 찬성: 100 단위 크기, 페이지 도중 `count` 변경 53회.
   - 반대: 그렇다면 `seriesNM`이 페이지 안 순번이어야 하는데 200건 응답도 1..200이다(2페이지였다면 1..100이 두 번이어야 할 것).
     1과 같은 원인의 다른 표현일 수 있다 — 수정 방향은 같다.
3. **우리 페이지 루프의 조기 종료 — 배제.** `_validate_realtime_sms_page`가 `count`를 강제하므로 `_collect_krex_pages`는 늘 `expected_count`
   분기로 가고, 모은 행이 `count`보다 적으면 다음 페이지를 읽거나 예외를 낸다. `num_of_rows` 기반 "짧은 페이지면 멈춤" 분기는 `count`가
   없을 때만 탄다. 다만 `_parse_page`가 해석 못 한 행을 조용히 빼므로 97 = "count 100 중 3행 해석 실패"였다면 다음 페이지를 읽어야 했고
   빈 페이지면 예외였을 것 — 성공으로 남은 97은 `count`도 97이었다는 뜻이다.
4. **시간 초과·부분 읽기 — 배제.** 잘린 JSON은 `JSON parse failure`(`KrexParseError`)가 되고 재조회 대상이다. 잘린 응답은 형식이 온전하고
   `seriesNM`이 연속이다.

## 6. 수정 방향(권장 순)

A. **돌발 감소 판정을 좁히고 재조회한다(필수, 작다).** 돌발 전용 기준을 둔다 — 예: 직전 성공 건수의 50~60% 미만이면 의심
   (`HIGHWAY_ABNORMAL_DROP_FACTOR`는 소통과 함께 쓰므로 돌발 전용 상수로 분리). 재조회 결과도 기준 미만이면 **실패로 남기지 말고**
   "마지막 성공 집합 유지"로 처리한다. 주의:
   - 실제로 집합이 크게 줄 수 있다(새벽·주말 100건대, 대량 해소). 기준은 "직전 1회"가 아니라 최근 N회(예: 1시간) 최대·중앙값으로 하고,
     연속 K회(예: 3회, 약 30분) 같은 작은 크기가 오면 받아들이는 탈출구를 둔다(소통의 `TRAFFIC_SHRINK_GUARD_MAX_STALE`과 같은 생각).
   - 지금 `confirmed`(두 완결 응답 같은 건수면 수용)는 잘린 크기가 두 번 같게 오면 통과한다 — 돌발은 "100행 경계 크기"(n % 100 ∈ {0, 9x})를
     추가 신호로 쓰거나, 재조회 간격을 두거나, 탈출구 쪽으로만 수용한다.
   - "실패"로 남기면 export가 503이 된다(`last_error`). 한 주기 503보다 "직전 집합 유지 + 경고 기록"이 소비자에게 낫다 — 상태를 어떻게
     남길지(성공 시각을 올리지 않고 `last_error`도 쓰지 않는 "보류") 정한다. 30분 신선도 한도와의 관계도 본다.
B. **봉투 메타데이터를 남긴다(권장).** `_collection_guard`에 `provider_count`·페이지 수·각 페이지 `numOfRows`/`pageNo`·조회 시간을 넣는다.
   python-krex-api의 `Page`가 이미 `total_count`·`num_of_rows`·`page_no`·`raw`를 준다 — `_collect_krex_pages`가 모아서 돌려주면 된다.
   제공기관 문의·재발 판정에 필요하다.
C. **export에 사라짐 유예를 둔다(선택, 소비자 계약 변경).** 활성 집합을 `collected_at >= last_success_at - grace`(예: 한 주기)로 넓히면
   A가 놓친 잘림도 흡수하지만, 실제 해소가 한 주기 늦게 보인다. Map 소유자와 합의가 필요하다 — A로 충분하면 하지 않는다.
D. **라이브러리 쪽(ADR-004).** "잘린 스냅샷" 판정이 응답 자체로 가능하다면(예: 봉투의 다른 필드) python-krex-api에서 `KrexParseError`
   (`ENVELOPE_DRIFT` 같은 재시도 가능 코드)로 올리는 것이 맞다. 지금 근거로는 응답 하나만 보고 판정할 신호가 없어 앱의 기준 비교(A)가 필요하다.
E. 하지 말 것: `numOfRows`를 100으로 낮춰 직접 페이지를 넘기는 것 — 페이지 도중 `count` 변경(53회)이 더 잦아질 수 있고 근본 원인을 못 고친다.

## 7. 수정 뒤 확인

- 단위 시험: 직전 성공 350건 → 97건 응답 → 재조회 97건 → 활성 집합 유지(성공 시각 그대로, export가 이전 집합을 낸다). 재조회 330건이면 330건 수용.
  실제 감소(새벽 120건이 3회 연속) → 탈출구로 수용. 빈 응답 경로(`INCIDENT-EMPTY-SET-20261124`) 회귀 없음. 소통 경로 변화 없음.
- 운영(배포 뒤 3~7일, 읽기 전용): §3 (1)·(2)로 성공 raw에 97~100·197~200 잘림이 **0건**인지, 대신 새 경고 문구(예: "kept last set")가 하루
  2~9회 남는지. (3)에 새 실패 문구가 늘지 않는지. export `/v1/service/exports/highway-incidents/active`의 503 빈도가 늘지 않는지.
  B를 했으면 짧은 응답의 `provider_count`가 N과 같은지(가설 1 확인).
- Map 쪽: 돌발 사라짐/재등장(한 주기 안의 해소→재발생) 건수 감소.

## 8. 배포·위험

- 코드만(스키마 변경 없음 — B도 `body_text` JSON 키 추가뿐). backend 이미지 재빌드 + 수집기 재기동. Odroid 배포는 Codex의 현재 런북(ADR-014).
- 위험: 기준을 너무 좁히면 실제 대량 해소를 몇 주기 늦게 반영하거나 계속 거부한다 → 탈출구 필수. 재조회는 KREX 호출을 잘림 1회당 1번
  늘린다(하루 2~9회 — 쿼터 영향 무시 가능).
- #383(identity 재설계)과 같은 함수들(`_store_incidents`, `_incident_identity`, 기준 계산)을 건드린다. 순서: #383 → 이 작업, 또는 한 PR.
  #383 뒤에도 잘림은 "사건이 사라졌다 다시 나타남"으로 남으므로 이 작업은 별도로 필요하다.
