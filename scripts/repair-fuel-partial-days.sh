#!/usr/bin/env bash
# 시도 9곳만으로 만들어진 4일(2026-11-10·11-18·12-05·12-16)의 유가 통계 복구. 1회용이고 운영 호스트에서 돌린다.
# 실행 전 docs/runbooks/deployment.md "일부 시도만 모은 날의 유가 통계 복구"를 읽는다.
#   repair-fuel-partial-days.sh backup              지금 폴더 아래 시각이 든 새 폴더에 백업하고 그 경로를 낸다
#   repair-fuel-partial-days.sh preview             미리 보기(ROLLBACK)
#   repair-fuel-partial-days.sh apply <백업 폴더>     백업을 확인한 뒤 적용
#   repair-fuel-partial-days.sh rollback <백업 폴더>  백업을 확인한 뒤 원래 행으로 되돌림
set -euo pipefail
umask 077

ROWS=2732  # 표마다 683행 × 4일(2026-12-23 운영에서 셈). 적용한 뒤의 표는 이 수가 아니므로 백업으로 쓰지 못한다.
WHERE="source='opinet_browser' AND day IN ('2026-11-10','2026-11-18','2026-12-05','2026-12-16')"
TABLES=(fuel_statistics_daily fuel_statistics_history)
SQL="$(cd "$(dirname "$0")" && pwd)/repair-fuel-partial-days.sql"
read -r -a PSQL <<<"${REPAIR_PSQL:-docker exec -i kor-travel-shared-postgres psql -p 11000 -U shared_admin -d kor_travel_transport}"
PSQL+=(-X -v ON_ERROR_STOP=1)

die() { echo "멈춤: $*" >&2; exit 1; }

check_rows() {
  local dir=$1 table found
  for table in "${TABLES[@]}"; do
    [ -f "$dir/$table.copy" ] || die "백업 파일이 없다: $dir/$table.copy"
    found=$(wc -l < "$dir/$table.copy")
    [ "$found" -eq "$ROWS" ] || die "$dir/$table.copy 는 ${found}행이다(${ROWS}행이어야 한다)"
  done
}

check_backup() {
  [ -n "$1" ] || die "백업 폴더를 적는다"
  check_rows "$1"
  [ -s "$1/SHA256SUMS" ] || die "끝까지 만들지 못한 백업이다: $1"
  (cd "$1" && sha256sum --check --status SHA256SUMS) || die "백업 파일이 만든 뒤에 바뀌었다: $1"
}

case "${1:-}" in
  backup)
    dir="$PWD/fuel-partial-days-$(date -u +%Y%m%dT%H%M%SZ)"
    mkdir "$dir"  # 있는 폴더는 쓰지 않는다
    for table in "${TABLES[@]}"; do
      "${PSQL[@]}" -Atc "COPY (SELECT * FROM $table WHERE $WHERE) TO STDOUT" </dev/null > "$dir/$table.copy"
    done
    check_rows "$dir"
    (cd "$dir" && sha256sum -- *.copy > SHA256SUMS)
    echo "백업 폴더: $dir"
    ;;
  preview) "${PSQL[@]}" -f - < "$SQL" ;;
  apply)
    check_backup "${2:-}"
    "${PSQL[@]}" -v apply=1 -f - < "$SQL"
    ;;
  rollback)
    check_backup "${2:-}"
    {
      echo "BEGIN; SET LOCAL lock_timeout = '5s'; SELECT pg_advisory_xact_lock(420061);"
      for table in "${TABLES[@]}"; do
        echo "DELETE FROM $table WHERE $WHERE;"
        echo "COPY $table FROM STDIN;"
        cat "$2/$table.copy"
        echo '\.'
        echo "DO \$\$ BEGIN IF (SELECT count(*) FROM $table WHERE $WHERE) <> $ROWS THEN RAISE EXCEPTION '되돌린 행 수가 다르다'; END IF; END \$\$;"
      done
      echo 'COMMIT;'
    } | "${PSQL[@]}" -f -
    echo '되돌렸다.'
    ;;
  *) die "backup, preview, apply <백업 폴더>, rollback <백업 폴더> 중 하나를 적는다" ;;
esac
