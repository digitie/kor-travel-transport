"""KOMSA 기항지 전체 목록으로 항구 좌표를 채우는 회귀 시험. 실제 호출은 하지 않는다."""

import asyncio
import json
from datetime import timedelta

import pytest
from kric import DomesticFerryPort, KricRateLimitError, KricServerError, PortCall
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.time_utils import now_utc
from app.db.session import create_engine_and_session_factory, init_database
from app.models import CollectionRun, FerryPort, RawApiResponse
from app.services import rail_maritime_collection as module
from app.services.rail_maritime_collection import (
    PORT_BUILDING_SOURCE,
    PORT_BUILDINGS,
    PORT_CALL_SOURCE,
    PORT_LINKS,
    PORT_PIER_ESTIMATE_SOURCE,
    PORT_PIER_SOURCE,
    PORT_PIERS,
    RailMaritimeCollectionService,
)

MOKPO = "SEA31010"


def port_calls(**changed) -> tuple[PortCall, ...]:
    """짝 표가 가리키는 기항지 전부. `changed`는 코드별로 바꿀 값이고 None이면 뺀다."""
    found = {}
    for link in PORT_LINKS.values():
        found[link.komsa_code] = dict(port_code=link.komsa_code, port_name=link.komsa_name, province_code="12",
                                      province_name="전남광주통합특별시", district_name=None, latitude=34.5, longitude=126.5,
                                      raw={"portcl_cd": link.komsa_code})
    for code, values in changed.items():
        found[code] = found[code] | values if values is not None else None
    return tuple(PortCall(**values) for values in found.values() if values)


class Client:
    def __init__(self, *answers) -> None:
        self.answers, self.calls = list(answers), 0

    async def get_all_port_calls(self):
        self.calls += 1
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def with_service(tmp_path, body) -> None:
    async def run():
        settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'ports.db'}", seed_sample_data=False)
        engine, factory = create_engine_and_session_factory(settings.database_url)
        await init_database(engine)
        try:
            async with factory() as session:
                job = CollectionRun(started_at=now_utc(), status="running", trigger="test")
                session.add(job)
                await session.commit()
                await body(RailMaritimeCollectionService(settings), session, job.id)
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_link_table_has_one_reason_per_port_and_keeps_known_wrong_places_out():
    import csv
    from importlib import resources

    rows = list(csv.DictReader(resources.files("app.services").joinpath("ferry_port_codes.csv").open(encoding="utf-8", newline="")))
    assert len(rows) == len(PORT_LINKS) == len({row["port_id"] for row in rows})
    assert all(row[name].strip() == row[name] != "" for row in rows for name in row)
    # 이름 검색이 부산과 다른 군의 같은 이름을 골랐던 곳, 이름과 시도로 물어 늘 0건이던 곳
    assert {PORT_LINKS[key].komsa_code for key in ("SEA96470", "SEA36140", MOKPO)} == {"D040", "E014", "F000"}
    # 부두를 하나로 정하지 못한 곳(서도/동도, 목포삼학, 당사_등대)은 넣지 않는다
    assert not {"SEA96530", "SEA31013", "SEA32111"} & (set(PORT_LINKS) | set(PORT_BUILDINGS) | set(PORT_PIERS))


def test_only_unconfirmed_piers_are_marked_as_estimates():
    assert {row["estimated"] for row in PORT_PIERS.values()} == {"Y", "N"}
    assert {row["port_name"] for row in PORT_PIERS.values() if row["estimated"] == "Y"} == {"여수_신월", "장도", "대둔_오리"}


@pytest.mark.parametrize("table", [PORT_BUILDINGS, PORT_PIERS])
def test_place_tables_have_an_address_and_reason_for_every_port(table):
    assert table and len({*PORT_LINKS, *PORT_BUILDINGS, *PORT_PIERS}) == len(PORT_LINKS) + len(PORT_BUILDINGS) + len(PORT_PIERS)
    for row in table.values():
        assert all(value.strip() == value != "" for value in row.values())
        assert 33 < float(row["latitude"]) < 38.7 and 124.5 < float(row["longitude"]) < 131


def test_list_is_read_once_and_reused_for_thirty_days(tmp_path):
    async def body(service, session, run_id):
        client = Client(port_calls(), port_calls())
        first = await service._port_calls(session, run_id, client)
        assert await service._port_calls(session, run_id, client) == first and client.calls == 1
        assert first["F000"].port_name == "목포" and first["F000"].raw == {"portcl_cd": "F000"}
        saved = await session.scalar(select(RawApiResponse))
        saved.received_at = now_utc() - timedelta(days=31)
        await session.commit()
        await service._port_calls(session, run_id, client)
        assert client.calls == 2

    with_service(tmp_path, body)


@pytest.mark.parametrize("answer", [
    KricRateLimitError("must-not-store-test-key"), KricServerError("KOMSA port call list is empty"),
    port_calls()[:100],  # 오류 없이 일부만 왔다
    tuple(PortCall(**{name: getattr(item, name) for name in item.__slots__} | {"port_name": "다른 이름"}) for item in port_calls()),
])
def test_failed_or_unlikely_list_is_not_accepted_and_waits_a_day(tmp_path, answer):
    async def body(service, session, run_id):
        client = Client(answer, port_calls())
        assert await service._port_calls(session, run_id, client) is None
        assert await service._port_calls(session, run_id, client) is None and client.calls == 1
        saved = await session.scalar(select(RawApiResponse))
        assert saved.parse_status == "failed" and "test-key" not in saved.parse_error + saved.body_text
        saved.received_at = now_utc() - timedelta(hours=25)
        await session.commit()
        assert await service._port_calls(session, run_id, client) and client.calls == 2

    with_service(tmp_path, body)


def test_request_is_reserved_before_it_is_sent(tmp_path):
    async def body(service, session, run_id):
        class Dies:
            async def get_all_port_calls(self):
                assert await session.scalar(select(func.count()).select_from(RawApiResponse).where(
                    RawApiResponse.source == PORT_CALL_SOURCE, RawApiResponse.parse_status == "pending")) == 1
                raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await service._port_calls(session, run_id, Dies())
        assert await service._port_calls(session, run_id, Client(port_calls())) is None

    with_service(tmp_path, body)


@pytest.mark.parametrize(("changed", "coordinate"), [
    ({}, (34.79, 126.39)), (None, None), ({"latitude": None}, None), ({"longitude": 0.0}, None), ({"port_name": "목포신항"}, None),
])
def test_only_the_confirmed_code_with_the_same_name_gives_a_location(changed, coordinate):
    values = None if changed is None else {"latitude": 34.79, "longitude": 126.39, **changed}
    calls = {item.port_code: item for item in port_calls(F000=values)}
    found = module._linked_call(calls, PORT_LINKS[MOKPO])
    assert (found and (found.latitude, found.longitude)) == coordinate


def test_collection_fills_links_keeps_admin_and_unlinks_the_rest(tmp_path):
    from test_rail_maritime_collection import _MaritimeClient

    names = {MOKPO: "목포", "SEA96470": "하리", "SEA10100": "인천", "SEA30010": "군산(이름 바뀜)", "SEA96141": "여수_신월(이름 바뀜)", "SEA34960": "장도", "SEA97151": "소경도_소경", "SEA32030": "다물도",
             "SEA31012": "목포국제", "SEA40511": "사량_덕동(이름 바뀜)"}

    class Maritime(_MaritimeClient):
        failed = False

        async def iter_ports(self, **_kwargs):
            for key, name in names.items():
                yield DomesticFerryPort(key, name, {"nodeId": key})

        async def get_all_port_calls(self):
            if self.failed:
                raise KricServerError("down")
            return port_calls(D040={"latitude": 37.7, "longitude": 126.2})

    async def run():
        settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'all.db'}", seed_sample_data=False,
                            maritime_reference_collection_enabled=True, port_guideline_collection_enabled=False,
                            data_go_kr_service_key="test-key")
        engine, factory = create_engine_and_session_factory(settings.database_url)
        await init_database(engine)
        client = Maritime()
        service = RailMaritimeCollectionService(settings, maritime_client_factory=lambda *_a, **_k: client)
        now = now_utc()

        def port(key, source, **raw):
            return FerryPort(source="data_go_kr_maritime", port_id=key, port_name=names[key], first_seen_at=now, last_seen_at=now,
                             latitude=35.0, longitude=129.0, location_source=source, location_point_count=1, raw_item_json=raw)

        try:
            async with factory() as session:
                session.add_all([port("SEA96470", "kakao_place", _kakao_place={}), port("SEA10100", "admin_manual", _manual_location={"revision": 1}),
                                 port("SEA96141", PORT_CALL_SOURCE), port("SEA40511", PORT_BUILDING_SOURCE), port("SEA32030", "kakao_place", _kakao_place={})])
                await session.commit()
                result = await service.collect_maritime_reference(session)
                assert (result["status"], result["port_location_count"], result["port_location_deferred_count"]) == ("success", 6, 0)

                async def places():
                    return {row.port_id: (row.latitude, row.location_source) for row in await session.scalars(
                        select(FerryPort).execution_options(populate_existing=True))}
                expected = {MOKPO: (34.5, PORT_CALL_SOURCE), "SEA96470": (37.7, PORT_CALL_SOURCE), "SEA10100": (35.0, "admin_manual"),
                            "SEA30010": (None, None), "SEA96141": (None, None), "SEA32030": (35.0, "kakao_place"),
                            "SEA31012": (34.78023, PORT_BUILDING_SOURCE), "SEA40511": (None, None),
                            "SEA97151": (34.71028, PORT_PIER_SOURCE), "SEA34960": (34.67944, PORT_PIER_ESTIMATE_SOURCE)}
                assert await places() == expected
                # 목록을 못 받은 날에는 지난 좌표를 그대로 둔다
                saved = await session.scalar(select(RawApiResponse).where(RawApiResponse.source == PORT_CALL_SOURCE))
                assert len(json.loads(saved.body_text)) == len(port_calls())
                saved.received_at = now_utc() - timedelta(days=31)
                await session.commit()
                client.failed = True
                result = await service.collect_maritime_reference(session)
                assert (result["status"], result["port_location_failed_calls"], result["port_location_deferred_count"]) == ("partial_success", 1, 3)
                assert await places() == expected
        finally:
            await engine.dispose()

    asyncio.run(run())
