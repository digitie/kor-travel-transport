"""Map 교통 current의 source 단위 원자적 갱신. commit/외부 호출은 소유하지 않는다."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import DateTime, Select, String, and_, bindparam, case, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time_utils import serialize_utc
from app.models import (
    CollectionRun,
    HighwayTrafficCurrent,
    HighwayTrafficCurrentState,
    HighwayTrafficSnapshot,
)

BATCH_SIZE = 400
_FIELDS = (
    "observed_at",
    "collected_at",
    "route_no",
    "route_name",
    "conzone_id",
    "conzone_name",
    "direction",
    "speed",
    "free_flow_speed",
    "congestion_level",
)


def select_snapshots_by_key(
    columns: Sequence[Any],
    *,
    source: str,
    pairs: Sequence[tuple[str, datetime]],
    dialect: str,
) -> Select[Any]:
    """관측 이력에서 `(identity_key, observed_at)` 쌍(중복 없음)의 행을 고르는 문장.

    PostgreSQL에서는 쌍을 배열 두 개로 보내 `unnest`와 조인한다 — 쌍마다 유일 키 `(source, observed_at, identity_key)` 한 번
    탐색이고, 실행 시 분할 가지치기로 그 관측 시각의 하루 분할만 읽는다. 문장 모양이 쌍 수와 무관해 준비 문장·계획을 다시 쓴다.
    예전 `(identity_key, observed_at) IN ((…), … 400쌍)`은 400갈래 OR이라 계획만 수십~백 ms였고(합성 운영 규모 x86 97ms),
    일반 계획은 분할(옛 legacy 포함 11개)마다 400갈래 BitmapOr를 만들었다(2026-12-12 운영 실측 호출당 0.56~1.08초, T5).
    SQLite(테스트)는 배열이 없어 같은 의미의 tuple IN을 쓴다.
    """
    snapshot = HighwayTrafficSnapshot
    if dialect != "postgresql":
        return select(*columns).where(
            snapshot.source == source,
            tuple_(snapshot.identity_key, snapshot.observed_at).in_(list(pairs)),
        )
    keys = (
        func.unnest(
            bindparam("snapshot_key_identities", [identity for identity, _ in pairs], type_=ARRAY(String)),
            bindparam("snapshot_key_observed_ats", [observed_at for _, observed_at in pairs],
                      type_=ARRAY(DateTime(timezone=True))),
        )
        .table_valued("identity_key", "observed_at")
        .render_derived(name="snapshot_keys")
    )
    return (
        select(*columns)
        .select_from(snapshot)
        .join(keys, and_(snapshot.identity_key == keys.c.identity_key, snapshot.observed_at == keys.c.observed_at))
        .where(snapshot.source == source)
    )


async def update_traffic_current(
    session: AsyncSession,
    *,
    source: str,
    scope_key: str,
    collection_run_id: int,
    pairs: set[tuple[str, datetime]],
    confirmed_at: datetime,
    changed: set[tuple[str, datetime]] | None = None,
    carry_forward_limit: int = 0,
    carry_forward_max_age: timedelta | None = None,
) -> bool:
    """호출자는 provider 완결 guard를 통과한 한 source 저장 transaction을 전달한다.

    current 표는 그 source/scope의 **지금 집합 그 자체**다(행에 세대 표지가 없다, 0058). 같은 transaction에서 집합 상태
    (`highway_traffic_current_states`: 세대·확인 시각·구성원 수)와 함께 바뀌므로 읽는 쪽(REPEATABLE READ)은 늘 한 세대만 본다.
    쓰기는 바뀐 구성원만 한다:

    * 이번 집합의 (identity, 관측 시각)이 current와 같고 값 정정(`changed`)도 없으면 그 행은 건드리지 않는다 — 원천이 멈춰 같은
      관측을 되풀이하는 주기에는 쓰기가 0이다. 예전에는 매 주기 모든 행의 세대 표지를 바꿔(인덱스 열) HOT도 안 되는 UPDATE를
      8천여 행 했다.
    * 새 관측·정정·새 구성원은 관측 이력에서 값을 읽어 upsert한다(더 새 관측만 덮는다 — 늦게 끝난 옛 run 보호).
    * 이번 집합에 없는 구성원은 지운다. 단 `carry_forward_limit`(이번 완결 응답에서 SDK가 격리한 무효 행 수) 이하로 빠졌으면 관측이
      `carry_forward_max_age` 안인 구성원은 남기고 `carried`로 표시한다(값·관측 시각은 그대로, 마지막 확인 시각은 직전 집합의
      확인 시각). 빠진 구간이 무효 행 수보다 많으면 실제 소멸이 섞인 것이라 남기지 않는다.

    행의 `collected_at`은 그 관측이 처음 저장된 시각이다(관측 이력과 같다). 내보내기의 항목별 마지막 확인 시각은 `carried`가 아니면
    집합 확인 시각이다(`export_current`).
    """
    run = (
        await session.execute(
            select(CollectionRun.started_at, CollectionRun.status).where(
                CollectionRun.id == collection_run_id,
            )
        )
    ).one()
    if run.status != "running":
        raise ValueError("진행 중인 수집 transaction만 current를 갱신할 수 있습니다")
    dialect = session.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    generation = str(uuid4())
    states = HighwayTrafficCurrentState.__table__
    await session.execute(
        insert(states)
        .values(
            source=source,
            scope_key=scope_key,
            generation=generation,
            attempt_started_at=run.started_at,
            attempt_order=collection_run_id,
            confirmed_at=confirmed_at,
            member_count=0,
        )
        .on_conflict_do_nothing(index_elements=["source", "scope_key"])
    )
    state = (
        (
            await session.execute(
                select(states)
                .where(
                    states.c.source == source,
                    states.c.scope_key == scope_key,
                )
                .with_for_update()
            )
        )
        .mappings()
        .one()
    )
    # 원천 완결 집합의 소유 순서는 DB run ID로 고정한다. wall clock 역행 때문에
    # 이후의 정상 수집을 영구적으로 막거나 늦은 옛 run을 새 집합으로 승인하지 않는다.
    if collection_run_id < state["attempt_order"]:
        return False
    previous_confirmed_at = state["confirmed_at"]
    # 같은 identity가 여러 관측을 포함해도 한 문장이 같은 PK를 두 번 갱신하지 않는다.
    latest: dict[str, datetime] = {}
    for identity, observed_at in pairs:
        if identity not in latest or observed_at > latest[identity]:
            latest[identity] = observed_at
    table = HighwayTrafficCurrent.__table__
    members = {
        row.identity_key: row
        for row in (await session.execute(
            select(table.c.identity_key, table.c.observed_at, table.c.carried).where(
                table.c.source == source, table.c.scope_key == scope_key,
            )
        )).all()
    }
    corrected = {key for key in (changed or ()) if latest.get(key[0]) == key[1]}
    stale = sorted(
        (identity, observed_at) for identity, observed_at in latest.items()
        if identity not in members
        or members[identity].carried
        or serialize_utc(members[identity].observed_at) != serialize_utc(observed_at)
        or (identity, observed_at) in corrected
    )
    # 한 번 만든 문장을 executemany로 보낸다(SQLAlchemy insertmanyvalues). 예전처럼 400행 VALUES 목록을 문장마다 새로 만들면
    # 컴파일 캐시가 듣지 않아 4코어 A55에서 문장당 수 초를 Python 쪽에서 썼다(운영 주기당 upsert 30~85초 중 DB 시간 약 6초).
    statement = insert(table)
    excluded = statement.excluded
    newer = or_(
        excluded.observed_at > table.c.observed_at,
        and_(
            excluded.observed_at == table.c.observed_at,
            excluded.collected_at > table.c.collected_at,
        ),
        and_(
            excluded.observed_at == table.c.observed_at,
            excluded.collected_at == table.c.collected_at,
            excluded.snapshot_order >= table.c.snapshot_order,
        ),
    )
    upsert = statement.on_conflict_do_update(
        index_elements=["source", "scope_key", "identity_key"],
        set_={
            "carried": False,
            **{
                field: case((newer, getattr(excluded, field)), else_=getattr(table.c, field))
                for field in ("snapshot_id", "snapshot_order", *_FIELDS)
            },
        },
    )
    for offset in range(0, len(stale), BATCH_SIZE):
        selected = stale[offset : offset + BATCH_SIZE]
        rows = (
            (
                await session.execute(
                    select_snapshots_by_key(
                        (
                            HighwayTrafficSnapshot.id.label("snapshot_id"),
                            HighwayTrafficSnapshot.identity_key,
                            *(getattr(HighwayTrafficSnapshot, field) for field in _FIELDS),
                        ),
                        source=source,
                        pairs=selected,
                        dialect=dialect,
                    )
                )
            )
            .mappings()
            .all()
        )
        if len(rows) != len(selected):
            raise ValueError("이번 수집의 실제 저장 point를 모두 찾을 수 없습니다")
        await session.execute(
            upsert,
            [{**dict(row), "source": source, "scope_key": scope_key, "carried": False,
              "snapshot_order": row["snapshot_id"]} for row in rows],
        )
    missing = [row for identity, row in members.items() if identity not in latest]
    keep: list[str] = []
    if (missing and len(missing) <= carry_forward_limit and carry_forward_max_age is not None):
        cutoff = serialize_utc(confirmed_at - carry_forward_max_age)
        keep = [row.identity_key for row in missing if serialize_utc(row.observed_at) >= cutoff]
    gone = [row.identity_key for row in missing if row.identity_key not in set(keep)]
    for offset in range(0, len(gone), BATCH_SIZE):
        await session.execute(table.delete().where(
            table.c.source == source, table.c.scope_key == scope_key,
            table.c.identity_key.in_(gone[offset : offset + BATCH_SIZE]),
        ))
    newly_carried = [row.identity_key for row in missing if row.identity_key in set(keep) and not row.carried]
    if newly_carried:
        # 직전 집합에 있던 구성원이다 — 마지막 확인 시각은 직전 집합의 확인 시각이다.
        await session.execute(
            table.update()
            .where(
                table.c.source == source, table.c.scope_key == scope_key,
                table.c.identity_key.in_(newly_carried),
            )
            .values(carried=True, collected_at=previous_confirmed_at)
        )
    await session.execute(
        states.update()
        .where(
            states.c.source == source,
            states.c.scope_key == scope_key,
        )
        .values(
            generation=generation,
            attempt_started_at=run.started_at,
            attempt_order=collection_run_id,
            confirmed_at=confirmed_at,
            member_count=len(latest) + len(keep),
        )
    )
    return True
