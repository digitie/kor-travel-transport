"""원천 형식 변경(schema drift)을 조용한 None·빈 결과로 넘기지 않는 회귀(2026-12-02 휴게소 필드 개명 사고)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from kric import StationCodeInfo
from krex.codes import Direction, ServiceAreaClass
from sqlalchemy import select

from app.core.config import Settings
from app.core.time_utils import now_utc
from app.db.session import create_engine_and_session_factory, init_database
from app.models import BusTerminalReference, CollectionRun, KricTimetableSnapshot, RawApiResponse
from app.services.kric_collection import KricTimetableCollectionService
from app.services.place_locations import PlaceLocationCollectionService, check_vworld_geocode_drift
from app.services.rest_area_collection import _DIRECTIONS, _FACILITY_CLASSES, _code_label
from app.services.schema_drift import (
    SourceSchemaDriftError,
    check_schema_drift,
    classified_error_name,
    is_schema_drift_error,
    run_error_message,
)

FIELDS = {"route_name": ("routeNm", "roadRouteNm"), "direction": ("directionContent",)}


def test_missing_key_in_every_row_is_drift_but_empty_value_and_sparse_key_are_not() -> None:
    check_schema_drift("src", "ep", [], FIELDS)  # 행이 없으면 볼 것이 없다.
    # 키는 있는데 값이 비었다 — 정상 None이다.
    check_schema_drift("src", "ep", [{"routeNm": "", "directionContent": None}], FIELDS)
    # 일부 행에만 없다 — 희소 필드다.
    check_schema_drift("src", "ep", [{"routeNm": "경부선"}, {"roadRouteNm": "x", "directionContent": "상행"}], FIELDS)
    with pytest.raises(SourceSchemaDriftError) as caught:
        check_schema_drift("krex", "restarea", [{"roadRouteNm": "경부선", "roadRouteDrc": "서울-비밀값"}], FIELDS,
                           known=("svarCd",))
    error = caught.value
    assert error.missing == {"direction": ("directionContent",)}
    assert error.unexpected == ("roadRouteDrc",)
    message = str(error)
    assert "direction(directionContent)" in message and "roadRouteDrc" in message and "restarea" in message
    assert "비밀값" not in message and "경부선" not in message  # 값은 싣지 않는다.
    assert isinstance(error, ValueError)


def test_unexpected_key_list_is_bounded() -> None:
    row = {f"k{index:02d}": 1 for index in range(30)}
    with pytest.raises(SourceSchemaDriftError) as caught:
        check_schema_drift("src", "ep", [row], {"name": ("name",)})
    assert len(caught.value.unexpected) == 10


def test_run_error_message_keeps_drift_detail_only_and_redacts_secrets() -> None:
    class KrexSchemaDriftError(Exception):  # 라이브러리 drift 예외는 이름 관례로 알아본다.
        pass

    library_error = KrexSchemaDriftError("restarea missing routeNm key=SECRET-KEY")
    assert is_schema_drift_error(library_error)
    assert run_error_message(library_error, secrets=("SECRET-KEY", None)) == (
        "KrexSchemaDriftError: restarea missing routeNm key=***")
    assert run_error_message(ValueError("https://x?serviceKey=SECRET-KEY")) == "ValueError"
    assert not is_schema_drift_error(ValueError("x"))
    assert len(run_error_message(SourceSchemaDriftError("s", "e" * 1000, {"a": ("a",)}, ()))) == 500


def test_rest_area_code_mapping_keeps_codes_outside_its_table_as_flags() -> None:
    unmapped: dict[str, str] = {}
    assert _code_label(_DIRECTIONS, Direction.UP, "direction", unmapped) == "up"
    assert _code_label(_FACILITY_CLASSES, ServiceAreaClass.GAS_STATION, "facility_class", unmapped) == "gas_station"
    assert _code_label(_DIRECTIONS, None, "direction", unmapped) is None
    assert unmapped == {}
    # krex Direction은 다른 엔드포인트와 공유해 방위값도 가진다. 컬럼은 비우되 원천 코드를 흔적으로 남긴다.
    assert _code_label(_DIRECTIONS, Direction.EAST, "direction", unmapped) is None
    assert unmapped == {"direction": "E"}


def test_vworld_geocode_drift_is_checked_only_on_ok_response() -> None:
    ok = {"status": "OK", "refined": {"text": "t", "structure": {
        "level1": "a", "level2": "b", "level4L": "c", "level5": "1"}},
        "result": {"crs": "EPSG:4326", "point": {"x": "127", "y": "37"}}}
    check_vworld_geocode_drift(ok)
    check_vworld_geocode_drift({"status": "NOT_FOUND"})
    renamed = {**ok, "refined": {"text": "t", "structure": {
        "level1": "a", "level2": "b", "roadName": "c", "level5": "1"}}}
    with pytest.raises(SourceSchemaDriftError, match="level4L"):
        check_vworld_geocode_drift(renamed)


class DriftedVworld:
    def __init__(self, **_kwargs) -> None:
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def search_place(self, query: str, *, size: int):
        # `title`이 `name`으로 바뀐 응답 — 예전에는 모든 후보가 이름 불일치로 빠져 unmatched만 쌓였다.
        item = {"name": query, "category": "도로시설 > 버스터미널/정류장 > 시외버스터미널",
                "point": {"x": "128.8", "y": "37.7"}, "address": {"parcel": "강원특별자치도 강릉시"}}
        return {"response": {"status": "OK", "record": {"total": "1"}, "result": {"items": [item]}}}


def test_vworld_search_drift_fails_the_run_with_its_message(tmp_path: Path, monkeypatch) -> None:
    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("app.services.place_locations.asyncio.sleep", no_sleep)
    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'drift.sqlite3'}",
                        seed_sample_data=False, place_location_collection_enabled=True,
                        vworld_api_key="test-key")
    engine, factory = create_engine_and_session_factory(settings.database_url)

    async def run() -> None:
        await init_database(engine)
        now = now_utc()
        async with factory() as session:
            session.add(BusTerminalReference(source="data_go_kr_tago", service_type="intercity",
                terminal_id="B1", terminal_name="강릉", city_name="강원도",
                first_seen_at=now, last_seen_at=now, raw_item_json={}))
            await session.commit()
            with pytest.raises(SourceSchemaDriftError):
                await PlaceLocationCollectionService(settings, client_factory=DriftedVworld).collect(session)
        async with factory() as session:
            run_row = await session.scalar(select(CollectionRun))
            assert run_row.status == "failed"
            assert "SourceSchemaDriftError" in run_row.error_message and "title(title)" in run_row.error_message
            receipt = await session.scalar(select(RawApiResponse))
            assert receipt.parse_status == "failed" and "title(title)" in receipt.parse_error
            bus = await session.scalar(select(BusTerminalReference))
            assert bus.latitude is None
        await engine.dispose()

    asyncio.run(run())


@pytest.mark.asyncio
async def test_kric_station_timetable_field_rename_fails_instead_of_storing_null(test_settings) -> None:
    settings = test_settings.model_copy(update={"kric_timetable_collection_enabled": True,
                                                "kric_service_key": "fake", "kric_timetable_max_calls": 1})

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def get_station_timetable(self, **params):
            # SDK가 `terminal_station_code`를 다른 이름으로 바꾼 행. 예전에는 getattr 기본값으로 null이 저장됐다.
            return [SimpleNamespace(rail_operator_code=params["rail_operator_code"], line_code=params["line_code"],
                station_code=params["station_code"], day_code=params["day_code"], arrival_time=None,
                departure_time="091500", origin_station_code="0310", terminal_code="0399", train_number="1")]

    code = StationCodeInfo(rail_operator_code="S1", rail_operator_name="운영기관", line_code="03",
                           line_name="3호선", station_code="0312", station_name="테스트역")
    engine, factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    service = KricTimetableCollectionService(settings, code_fetcher=AsyncMock(return_value=((code,), None)),
                                             client_factory=lambda *a, **kw: Client(), sleep=AsyncMock())
    async with factory() as session:
        with pytest.raises(RuntimeError, match="AttributeError"):
            await service.collect(session)
        assert await session.scalar(select(KricTimetableSnapshot)) is None
        run_row = await session.scalar(select(CollectionRun).order_by(CollectionRun.id.desc()))
        assert run_row.status == "failed" and run_row.error_message == "AttributeError"
    await engine.dispose()


def test_provider_error_subclass_is_classified_by_isinstance_not_exact_name() -> None:
    from kric import KricRateLimitError
    from vworld import VworldAuthError, VworldRateLimitError

    class VworldKeyExpiredError(VworldAuthError):
        pass

    class KricDailyQuotaError(KricRateLimitError):
        pass

    bases = (VworldAuthError, VworldRateLimitError)
    assert classified_error_name(VworldKeyExpiredError("x"), bases) == "VworldAuthError"
    assert classified_error_name(KricDailyQuotaError("x"), (KricRateLimitError,)) == "KricRateLimitError"
    assert classified_error_name(ValueError("x"), bases) is None


def test_vadahub_schema_error_subclass_is_reported_as_schema_change(tmp_path: Path) -> None:
    from vadahub import SchemaError

    from app.models import FerryReferenceSnapshot
    from app.schemas import FerryReferenceData, FerryReferenceRow
    from app.services.vadahub_collection import SOURCES, VadaHubCollectionService

    class SchemaDriftError(SchemaError):  # python-vadahub-api#21과 같은 계층
        pass

    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'ferry.sqlite'}",
                        vadahub_collection_enabled=True, vadahub_archive_directory=str(tmp_path / "archive"))
    engine, factory = create_engine_and_session_factory(settings.database_url)

    async def fetch(key):
        if key == "official_terminals":
            raise SchemaDriftError("official_terminals: 사라진 필드 terminal_name(trmnlNm)")
        return FerryReferenceData(dataset=key, title=SOURCES[key][0], source="vadahub:test",
            source_url="https://vadahub.go.kr/renew/spaceData/index.do", source_version="2019-12-10",
            source_sha256="a" * 64, collected_at=now_utc(),
            items=[FerryReferenceRow(record_id="001", kind="route", departure="목포", arrival="제주")])

    async def run() -> None:
        await init_database(engine)
        try:
            async with factory() as session:
                result = await VadaHubCollectionService(settings, fetcher=fetch).collect(session)
                detail = result["failure_details"][0]
                assert (detail["dataset"], detail["stage"], detail["error_code"]) == (
                    "official_terminals", "provider_parse", "VADAHUB_SCHEMA_CHANGED")
                snapshot = await session.get(FerryReferenceSnapshot, "official_terminals")
                assert snapshot.last_error == "SchemaDriftError"  # 공개 응답에는 이름만
                run_row = await session.scalar(select(CollectionRun).order_by(CollectionRun.id.desc()))
                assert run_row.status == "partial_success"
                assert "terminal_name(trmnlNm)" in run_row.error_message
        finally:
            await engine.dispose()

    asyncio.run(run())


def test_drift_records_are_source_wide_not_target_failures() -> None:
    from app.services.place_locations import _target_failure
    from app.services.schema_drift import is_schema_drift_record

    assert is_schema_drift_record("SourceSchemaDriftError: vworld_place 원천 형식 변경 …")
    assert is_schema_drift_record("VworldSchemaDriftError")
    assert not is_schema_drift_record("ValueError") and not is_schema_drift_record(None)
    assert not is_schema_drift_record("RuntimeError: SchemaDriftError mentioned later")
    assert _target_failure("failed", "VworldSchemaDriftError: search 응답에 title 없음") is None
    assert _target_failure("failed", "RuntimeError") is True


def test_repeated_drift_failures_do_not_push_a_target_into_long_backoff(tmp_path: Path) -> None:
    from datetime import timedelta

    from app.services.place_locations import FAILED_TARGET_BACKOFF_SLACK

    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'backoff.sqlite3'}", seed_sample_data=False)
    engine, factory = create_engine_and_session_factory(settings.database_url)

    async def receipts(session, endpoint: str, error: str) -> RawApiResponse:
        now = now_utc()
        rows = [RawApiResponse(source="vworld_place", endpoint=endpoint, request_params_json={}, status_code=0,
                               body_text="null", received_at=now - timedelta(days=3 - index),
                               parse_status="failed", parse_error=error) for index in range(3)]
        session.add_all(rows)
        await session.commit()
        return rows[-1]

    async def run() -> None:
        await init_database(engine)
        async with factory() as session:
            drift = await receipts(session, "vworld:port:P1", "VworldSchemaDriftError: items에 title 없음")
            own = await receipts(session, "vworld:port:P2", "RuntimeError")
            # 형식 변경 3회 연속이어도 다음 정기 실행에 다시 부른다(원천이 고쳐지면 바로 회복).
            assert await PlaceLocationCollectionService._retry_after(session, "vworld:port:P1", drift) == (
                timedelta(days=1) - FAILED_TARGET_BACKOFF_SLACK)
            # 대상 자신의 실패 3회는 지금처럼 4일 대기다.
            assert await PlaceLocationCollectionService._retry_after(session, "vworld:port:P2", own) == (
                timedelta(days=4) - FAILED_TARGET_BACKOFF_SLACK)
        await engine.dispose()

    asyncio.run(run())


def test_library_drift_error_from_vworld_client_fails_the_run_without_target_backoff(tmp_path: Path,
                                                                                      monkeypatch) -> None:
    class VworldSchemaDriftError(Exception):  # python-vworld-api#5와 같은 이름 관례
        pass

    class Client(DriftedVworld):
        async def search_place(self, query: str, *, size: int):
            raise VworldSchemaDriftError("search(place) items: title(title) 키 없음")

    async def no_sleep(_seconds: float) -> None:
        return None

    monkeypatch.setattr("app.services.place_locations.asyncio.sleep", no_sleep)
    settings = Settings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'lib.sqlite3'}",
                        seed_sample_data=False, place_location_collection_enabled=True, vworld_api_key="test-key")
    engine, factory = create_engine_and_session_factory(settings.database_url)

    async def run() -> None:
        from app.services.place_locations import _target_failure

        await init_database(engine)
        now = now_utc()
        async with factory() as session:
            session.add(BusTerminalReference(source="data_go_kr_tago", service_type="intercity",
                terminal_id="B1", terminal_name="강릉", city_name="강원도",
                first_seen_at=now, last_seen_at=now, raw_item_json={}))
            await session.commit()
            with pytest.raises(VworldSchemaDriftError):
                await PlaceLocationCollectionService(settings, client_factory=Client).collect(session)
        async with factory() as session:
            run_row = await session.scalar(select(CollectionRun))
            assert run_row.status == "failed" and "title(title)" in run_row.error_message
            receipt = await session.scalar(select(RawApiResponse))
            assert _target_failure(receipt.parse_status, receipt.parse_error) is None
        await engine.dispose()

    asyncio.run(run())


def test_krex_drift_parse_errors_are_not_recalled_by_code_retryable_or_class() -> None:
    from krex import KrexParseError, KrexPartialParseError  # noqa: F401 — 계층 확인용

    from app.services.transport_collection import TransportCollectionService

    transient = TransportCollectionService._transient_parse_error

    class KrexSchemaDriftError(KrexParseError):  # python-krex-api#23과 같은 계층·속성의 대역
        retryable = False

    # 문장 앞머리가 "failed to parse response record"가 아니어도 code·retryable·계층으로 결정적 실패다.
    assert not transient(KrexParseError("traffic.flow list rows lost conzoneId", code="SCHEMA_DRIFT"))
    assert not transient(KrexParseError("traffic.flow envelope has no list", code="ENVELOPE_DRIFT"))
    assert not transient(KrexSchemaDriftError("traffic.flow: 사라진 필드 conzone_id(conzoneId)"))
    flagged = KrexParseError("whatever")
    flagged.retryable = False
    assert not transient(flagged)
    # 기존 분류는 그대로: 행 해석 실패 문장은 결정적, 잘린 JSON 등은 한 번 다시 본다.
    assert not transient(KrexParseError("failed to parse response record: 'conzoneId'"))
    assert transient(KrexParseError("JSON parse failure"))
    assert transient(KrexParseError("JSON parse failure", code="PARSE"))
