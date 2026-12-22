-- 오피넷 수집이 시도 16곳 중 9곳만 모은 날(2026-11-10·11-18·12-05·12-16)의 일별 유가 통계를 바로잡는다. 1회용.
-- 실행 전 docs/runbooks/deployment.md "일부 시도만 모은 날의 유가 통계 복구"를 읽는다. 기본은 미리 보기(ROLLBACK)다.
-- 직접 돌리지 않고 repair-fuel-partial-days.sh(백업·미리 보기·적용·되돌리기)로 부른다. `-v apply=1`이 적용이다.
-- 11-10·12-05: 같은 날(KST)의 완전한 수집 세대가 fuel_region_summaries에 영구 보존돼 있다. 시도·시군구 행은 그대로
--   옮기고 전국 행은 시도 행을 합쳐 만든다.
-- 11-18·12-16: 완전한 세대가 없다. 9곳의 시도·시군구 값은 맞으므로 두고, 틀린 전국 행만 지운다(그날 전국 점만 빈다).
\if :{?apply}
\else
\set apply 0
\endif
\set source opinet_browser
BEGIN;
SET LOCAL statement_timeout = '60s';
SET LOCAL lock_timeout = '5s';
SELECT pg_advisory_xact_lock(420061);  -- 유가 통계 게시(lock_fuel_statistics)와 같은 잠금

CREATE TEMP TABLE plan ON COMMIT DROP AS
SELECT day, bool_or(sidos = 16) AS rebuild,
       max(generated_at) FILTER (WHERE sidos = 16) AS generated_at
FROM (
    SELECT (generated_at AT TIME ZONE 'Asia/Seoul')::date AS day, generated_at, count(*) AS sidos
    FROM fuel_region_summaries
    WHERE source = :'source' AND scope = 'sido' AND product_code = 'B027'
      AND generated_at >= '2026-11-10 00:00+09' AND generated_at < '2026-12-17 00:00+09'
    GROUP BY generated_at
) AS generations
WHERE day IN ('2026-11-10', '2026-11-18', '2026-12-05', '2026-12-16')
GROUP BY day;

DO $$
BEGIN
    -- 이 4일 말고도 일부 시도로 끝난 날이 있으면 그날까지 살핀 뒤 고친다.
    IF (SELECT array_agg(day ORDER BY day) FROM (
        SELECT day FROM fuel_statistics_daily
        WHERE source = 'opinet_browser' AND scope = 'sido' AND product_code = 'B027' GROUP BY day HAVING count(*) <> 16
    ) AS partial) IS DISTINCT FROM ARRAY['2026-11-10', '2026-11-18', '2026-12-05', '2026-12-16']::date[] THEN
        RAISE EXCEPTION '시도 16곳이 아닌 날이 예상한 4일과 다르다(이미 고쳤거나 새로 생겼다)';
    END IF;
    IF (SELECT array_agg((day, rebuild)::text ORDER BY day) FROM plan) IS DISTINCT FROM
       ARRAY['(2026-11-10,t)', '(2026-11-18,f)', '(2026-12-05,t)', '(2026-12-16,f)'] THEN
        RAISE EXCEPTION '완전한 세대가 예상과 다르다: %', (SELECT array_agg(plan::text) FROM plan);
    END IF;
    -- 이미 고쳤거나(시도 16곳) 다른 세대가 덮은 날은 다시 쓰지 않는다.
    IF EXISTS (SELECT FROM plan WHERE 9 <> (
        SELECT count(*) FROM fuel_statistics_daily AS d
        WHERE d.source = 'opinet_browser' AND d.day = plan.day AND d.scope = 'sido' AND d.product_code = 'B027')) THEN
        RAISE EXCEPTION '대상 날짜의 일별 행이 시도 9곳이 아니다(이미 고쳤을 수 있다)';
    END IF;
END $$;

CREATE TEMP TABLE rebuilt ON COMMIT DROP AS
WITH regions AS (
    SELECT p.day, r.* FROM plan AS p
    JOIN fuel_region_summaries AS r ON r.source = :'source' AND r.generated_at = p.generated_at
    WHERE p.rebuild
), totals AS (
    SELECT day, generated_at, product_code, sum(station_count)::int AS n,
           sum(average_price * station_count) / sum(station_count) AS average,
           min((metrics_json->>'minimum_price')::numeric) AS minimum,
           max((metrics_json->>'maximum_price')::numeric) AS maximum,
           sum(station_count * ((metrics_json->>'standard_deviation')::numeric ^ 2 + average_price ^ 2))
               / sum(station_count) AS mean_square,
           -- 옛 세대(2026-11-10 등)의 지표에는 최저가 10곳 순위가 없다. 그날의 원래 일별 행도 없었으므로 만들지 않는다.
           bool_and(coalesce((metrics_json->>'ranking_complete')::boolean, false)) AS ranked
    FROM regions WHERE scope = 'sido' GROUP BY day, generated_at, product_code
), ranked AS (
    SELECT t.day, t.product_code, station, row_number() OVER (
        PARTITION BY t.day, t.product_code
        ORDER BY (station->>'price')::numeric, station->>'station_key' COLLATE "C") AS rank
    FROM totals AS t
    JOIN regions AS r ON r.day = t.day AND r.product_code = t.product_code AND r.scope = 'sido'
    CROSS JOIN LATERAL jsonb_array_elements(r.metrics_json::jsonb->'cheapest_stations') AS station
    WHERE t.ranked
), nationwide AS (
    SELECT t.day, t.generated_at, t.product_code, jsonb_build_object(
        'station_count', t.n, 'average_price', round(t.average, 2),
        'minimum_price', t.minimum, 'maximum_price', t.maximum, 'price_spread', round(t.maximum - t.minimum, 2),
        'standard_deviation', round(sqrt(greatest(0, t.mean_square - t.average ^ 2)), 2),
        'saving_50l', round((t.average - t.minimum) * 50, 2),
        'cheapest_station', (SELECT r.metrics_json->'cheapest_station' FROM regions AS r
                             WHERE r.day = t.day AND r.product_code = t.product_code AND r.scope = 'sido'
                               AND (r.metrics_json->>'minimum_price')::numeric = t.minimum
                             ORDER BY r.metrics_json->'cheapest_station'->>'station_key' COLLATE "C" LIMIT 1),
        'cheapest_station_count', (SELECT sum((r.metrics_json->>'cheapest_station_count')::int) FROM regions AS r
                                   WHERE r.day = t.day AND r.product_code = t.product_code AND r.scope = 'sido'
                                     AND (r.metrics_json->>'minimum_price')::numeric = t.minimum))
        || CASE WHEN t.ranked THEN jsonb_build_object('ranking_complete', true, 'cheapest_stations', (
            SELECT jsonb_agg(station ORDER BY rank) FROM ranked AS k
            WHERE k.day = t.day AND k.product_code = t.product_code AND rank <= 10)) ELSE '{}' END AS metrics
    FROM totals AS t
)
SELECT scope, '[' || to_json(split_part(region_key, ':', 2))::text
       || CASE WHEN scope = 'sigungu' THEN ',' || to_json(split_part(region_key, ':', 3))::text ELSE '' END || ']' AS scope_key,
       product_code, day, generated_at, label, metrics_json::jsonb AS metrics
FROM regions
UNION ALL
SELECT 'nationwide', 'all', product_code, day, generated_at, '전국', metrics FROM nationwide;

CREATE TEMP TABLE before ON COMMIT DROP AS
SELECT day, product_code, (metrics_json->>'average_price')::numeric AS average, (metrics_json->>'station_count')::int AS n
FROM fuel_statistics_daily WHERE source = :'source' AND scope = 'nationwide' AND day IN (SELECT day FROM plan);

DELETE FROM fuel_statistics_history AS h USING plan AS p
WHERE h.source = :'source' AND h.day = p.day AND (p.rebuild OR h.scope = 'nationwide');
DELETE FROM fuel_statistics_daily AS d USING plan AS p
WHERE d.source = :'source' AND d.day = p.day AND (p.rebuild OR d.scope = 'nationwide');
INSERT INTO fuel_statistics_daily (source, scope, scope_key, product_code, day, generated_at, label, metrics_json)
SELECT :'source', scope, scope_key, product_code, day, generated_at, label, metrics FROM rebuilt;
INSERT INTO fuel_statistics_history (source, scope, scope_key, product_code, day, generated_at, label,
                                     average_price, minimum_price, maximum_price, station_count)
SELECT :'source', scope, scope_key, product_code, day, generated_at, label, (metrics->>'average_price')::numeric,
       (metrics->>'minimum_price')::numeric, (metrics->>'maximum_price')::numeric, (metrics->>'station_count')::int
FROM rebuilt;

DO $$
BEGIN
    IF EXISTS (SELECT FROM rebuilt WHERE metrics->'cheapest_station'->>'station_key' IS NULL) THEN
        RAISE EXCEPTION '최저가 주유소가 없는 행이 있다';
    END IF;
END $$;

\echo '날짜별 행 수(시도 16·시군구 230·전국 유종 수가 보여야 한다. 전국 0은 지운 날이다)'
SELECT p.day, p.rebuild, count(*) AS daily_rows,
       count(*) FILTER (WHERE d.scope = 'sido' AND d.product_code = 'B027') AS sido,
       count(*) FILTER (WHERE d.scope = 'sigungu' AND d.product_code = 'B027') AS sigungu,
       count(*) FILTER (WHERE d.scope = 'nationwide') AS nationwide,
       (SELECT count(*) FROM fuel_statistics_history AS h WHERE h.source = :'source' AND h.day = p.day) AS history_rows
FROM plan AS p JOIN fuel_statistics_daily AS d ON d.source = :'source' AND d.day = p.day
GROUP BY p.day, p.rebuild ORDER BY p.day;
\echo '전국 값: 전 → 후'
SELECT b.day, b.product_code, b.average AS old_average, h.average_price AS new_average, b.n AS old_n, h.station_count AS new_n
FROM before AS b LEFT JOIN fuel_statistics_history AS h ON h.source = :'source' AND h.scope = 'nationwide'
    AND h.day = b.day AND h.product_code = b.product_code
ORDER BY b.day, b.product_code;

\if :apply
COMMIT;
\echo '적용했다.'
\else
ROLLBACK;
\echo '미리 보기만 했다(ROLLBACK).'
\endif
