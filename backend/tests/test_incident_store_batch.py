"""돌발 상황 저장(`_store_incidents`)의 묶음 처리(0059 무렵 — 행마다 SELECT 2·UPDATE 1·INSERT 1을 보내던 구현을 대체).

의미는 옛 구현과 같다: identity의 최근 행과 상태가 같으면 그 행의 `collected_at`만 올리고, 다르면 새 상태 이력 행을 넣는다.
같은 응답에 같은 identity가 두 번 오면 처음 항목만 본다. 문장 수는 항목 수와 무관하게 몇 개로 묶인다.
"""

import asyncio
from datetime import timedelta
from unittest.mock import patch

from krex import Incident
from sqlalchemy import event, select

from app.core.time_utils import now_utc, serialize_utc
from app.models import CollectionRun, HighwayIncidentSnapshot
from app.services.transport_collection import INCIDENT_SOURCE, TransportCollectionService, _latest_incident_rows


def _incident(series_no: int, *, status: str = "처리중", message: str = "공사 중") -> Incident:
    return Incident(series_no=series_no, incident_type="공사", process_status=status,
                    route_no="0010", route_name="경부고속도로", latitude=37.5, longitude=127.25,
                    occurred_date="20261211", occurred_time="0900", incident_type_code="02",
                    direction=None, message=message, point_name="시험 구간", process_status_code="01",
                    congestion_length=None, raw={"seriesNo": series_no})


def test_batched_incident_store_keeps_reobservation_and_history_semantics(client):
    old = now_utc() - timedelta(hours=3)
    recent = now_utc() - timedelta(minutes=1)

    async def run():
        service = TransportCollectionService(client.app.state.settings)
        async with client.app.state.session_factory() as session:
            run = CollectionRun(trigger="test", started_at=old, status="success")
            session.add(run)
            await session.flush()
            with patch("app.services.transport_collection.now_utc", return_value=old):
                assert await service._store_incidents(session, run.id, (_incident(1), _incident(2))) == 2
            await session.commit()
            response = (
                _incident(1),                      # 상태 그대로 → 재관측(collected_at만 올린다)
                _incident(2, status="처리완료"),    # 상태 바뀜 → 새 이력 행
                _incident(3),                      # 처음 → 새 행
                _incident(3, message="중복 뒤 항목"),  # 같은 identity 두 번째 → 무시
            )
            with patch("app.services.transport_collection.now_utc", return_value=recent):
                assert await service._store_incidents(session, run.id, response) == 2
            await session.commit()
            rows = (await session.execute(select(
                HighwayIncidentSnapshot.identity_key, HighwayIncidentSnapshot.observed_at,
                HighwayIncidentSnapshot.collected_at, HighwayIncidentSnapshot.process_status,
                HighwayIncidentSnapshot.message,
            ).where(HighwayIncidentSnapshot.source == INCIDENT_SOURCE).order_by(
                HighwayIncidentSnapshot.identity_key, HighwayIncidentSnapshot.observed_at,
            ))).all()
            return [(key, serialize_utc(observed), serialize_utc(collected), status, message)
                    for key, observed, collected, status, message in rows]

    rows = asyncio.run(run())
    assert rows == [
        ("series:1", old, recent, "처리중", "공사 중"),
        ("series:2", old, old, "처리중", "공사 중"),
        ("series:2", recent, recent, "처리완료", "공사 중"),
        ("series:3", recent, recent, "처리중", "공사 중"),
    ]


def test_batched_incident_store_statement_count_does_not_grow_with_items(client):
    old = now_utc() - timedelta(hours=3)
    recent = now_utc() - timedelta(minutes=1)
    statements: list[str] = []

    def count(_conn, _cursor, statement, *_args):
        if "highway_incident_snapshots" in statement:
            statements.append(statement)

    async def run():
        service = TransportCollectionService(client.app.state.settings)
        engine = client.app.state.engine.sync_engine
        async with client.app.state.session_factory() as session:
            run = CollectionRun(trigger="test", started_at=old, status="success")
            session.add(run)
            await session.flush()
            with patch("app.services.transport_collection.now_utc", return_value=old):
                assert await service._store_incidents(session, run.id, tuple(_incident(n) for n in range(60))) == 60
            await session.commit()
            # 절반은 그대로(재관측), 절반은 상태가 바뀌고, 20개는 새로 온다.
            response = tuple(_incident(n, status="처리완료" if n % 2 else "처리중") for n in range(80))
            event.listen(engine, "before_cursor_execute", count)
            try:
                with patch("app.services.transport_collection.now_utc", return_value=recent):
                    assert await service._store_incidents(session, run.id, response) == 50
                await session.commit()
            finally:
                event.remove(engine, "before_cursor_execute", count)

    asyncio.run(run())
    # 최근 행 조회 1 + 재관측 UPDATE 1 + 같은 키 확인 1 + INSERT(executemany) 1.
    assert len(statements) <= 4, statements


def test_incident_latest_row_is_newest_of_long_history(client):
    """identity 이력이 길어도 최근 행 하나만 비교 대상이다(T5 — PostgreSQL은 identity마다 유일 키 인덱스 LIMIT 1)."""
    base = now_utc() - timedelta(hours=5)
    statements: list[str] = []

    def record(_conn, _cursor, statement, *_args):
        if "highway_incident_snapshots" in statement and statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    async def run():
        service = TransportCollectionService(client.app.state.settings)
        engine = client.app.state.engine.sync_engine
        async with client.app.state.session_factory() as session:
            run = CollectionRun(trigger="test", started_at=base, status="success")
            session.add(run)
            await session.flush()
            # 같은 `series:7`에 상태가 번갈아 바뀌는 이력 4행(KREX seriesNM은 응답 안 순번이라 운영에서 흔하다).
            for step, message in enumerate(("가", "나", "가", "나")):
                with patch("app.services.transport_collection.now_utc", return_value=base + timedelta(minutes=step)):
                    assert await service._store_incidents(session, run.id, (_incident(7, message=message),)) == 1
                await session.commit()
            latest_at = base + timedelta(minutes=10)
            event.listen(engine, "before_cursor_execute", record)
            try:
                with patch("app.services.transport_collection.now_utc", return_value=latest_at):
                    # 가장 최근 상태("나")와 같다 → 새 행 없이 최근 행만 재관측.
                    assert await service._store_incidents(session, run.id, (_incident(7, message="나"),)) == 0
                await session.commit()
            finally:
                event.remove(engine, "before_cursor_execute", record)
            rows = (await session.execute(select(
                HighwayIncidentSnapshot.observed_at, HighwayIncidentSnapshot.collected_at, HighwayIncidentSnapshot.message,
            ).where(HighwayIncidentSnapshot.identity_key == "series:7").order_by(HighwayIncidentSnapshot.observed_at))).all()
            return engine.dialect.name, [(serialize_utc(o), serialize_utc(c), m) for o, c, m in rows], latest_at

    dialect, rows, latest_at = asyncio.run(run())
    assert [message for _, _, message in rows] == ["가", "나", "가", "나"]
    assert [collected for _, collected, _ in rows] == [
        base, base + timedelta(minutes=1), base + timedelta(minutes=2), latest_at,
    ]
    if dialect == "postgresql":
        assert any("LATERAL" in statement and "row_number" not in statement for statement in statements), statements


def test_latest_incident_rows_dedupes_identities(client):
    """같은 identity가 입력에 두 번 와도 최근 행은 한 번이다(PostgreSQL LATERAL은 입력마다 행을 낸다, T5)."""
    base = now_utc() - timedelta(hours=1)

    async def run():
        service = TransportCollectionService(client.app.state.settings)
        async with client.app.state.session_factory() as session:
            run = CollectionRun(trigger="test", started_at=base, status="success")
            session.add(run)
            await session.flush()
            for step, message in enumerate(("가", "나")):
                with patch("app.services.transport_collection.now_utc", return_value=base + timedelta(minutes=step)):
                    await service._store_incidents(session, run.id, (_incident(1, message=message), _incident(2)))
                await session.commit()
            dialect = session.get_bind().dialect.name
            rows = (await session.execute(_latest_incident_rows(
                HighwayIncidentSnapshot.__table__, ["series:1", "series:2", "series:1", "series:9"], dialect,
            ))).all()
            return sorted((row.identity_key, row.message) for row in rows)

    assert asyncio.run(run()) == [("series:1", "나"), ("series:2", "공사 중")]
