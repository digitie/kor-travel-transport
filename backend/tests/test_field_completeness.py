"""필드 채움률 품질 게이트(2026-12-02 휴게소 필드 이름 변경 사고 방어)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import date
from types import SimpleNamespace

import pytest
from krex import RestArea
from krex.exceptions import KrexParseError
from sqlalchemy import select

from app.core.config import Settings
from app.db.session import create_engine_and_session_factory, init_database
from app.models import CollectionRun, RestAreaReference, TransportCollectionState
from app.services.field_completeness import (
    COLLAPSED_RATIO,
    DEGRADED_ERROR_CODE,
    DEGRADED_EVENT,
    FieldCompletenessDegradedError,
    evaluate,
)
from app.services.rest_area_collection import REST_AREA_SOURCE, RestAreaCollectionService, safe_error_message

SECRET = "rest-area-secret-key-0123456789"


# --- 순수 판정 규칙 -------------------------------------------------------------------------------------------------


def test_all_null_field_on_non_empty_batch_is_degraded_without_history() -> None:
    degraded, baseline = evaluate({"route_name": (0, 215), "latitude": (215, 215)}, None, max_drop=0.3)
    assert [(item.field, item.rule, item.baseline) for item in degraded] == [("route_name", "all_null", None)]
    # degraded 필드는 기준선에 들어가지 않고, 정상 필드만 기준선이 된다.
    assert baseline == {"latitude": 1.0}


def test_populated_field_collapsing_to_near_zero_is_degraded() -> None:
    degraded, baseline = evaluate({"direction": (1, 215)}, {"direction": 0.98}, max_drop=0.99)
    assert 1 / 215 <= COLLAPSED_RATIO
    assert [(item.field, item.rule) for item in degraded] == [("direction", "collapsed")]
    assert baseline == {"direction": 0.98}  # 떨어진 값으로 기준선을 바꾸지 않는다


def test_ratio_drop_beyond_configured_amount_is_degraded() -> None:
    degraded, _ = evaluate({"phone_number": (50, 100)}, {"phone_number": 0.9}, max_drop=0.3)
    assert [(item.field, item.rule, item.ratio, item.baseline) for item in degraded] == [
        ("phone_number", "dropped", 0.5, 0.9)]
    # 설정값 이하의 하락은 정상이고 새 기준선이 된다.
    degraded, baseline = evaluate({"phone_number": (65, 100)}, {"phone_number": 0.9}, max_drop=0.3)
    assert degraded == ()
    assert baseline == {"phone_number": 0.65}
    # 같은 하락도 더 엄격한 설정에서는 degraded다.
    degraded, _ = evaluate({"phone_number": (65, 100)}, {"phone_number": 0.9}, max_drop=0.2)
    assert [item.rule for item in degraded] == ["dropped"]


def test_sparse_field_is_not_collapsed_and_empty_batch_is_not_judged() -> None:
    # 기준선이 50% 미만이던 필드가 0에 가깝게 떨어져도 하락 폭이 설정 이하면 정상이다(원래 듬성한 필드).
    degraded, baseline = evaluate({"english_name": (1, 200)}, {"english_name": 0.2}, max_drop=0.3)
    assert degraded == ()
    assert baseline == {"english_name": 0.005}
    degraded, baseline = evaluate({"route_name": (0, 0)}, {"route_name": 1.0}, max_drop=0.3)
    assert degraded == ()
    assert baseline == {"route_name": 1.0}


# --- 휴게소 기준정보 수집 통합 --------------------------------------------------------------------------------------


def _settings(test_settings: Settings, **values: object) -> Settings:
    """공용 `test_settings`의 DB(기본 임시 SQLite, CI는 PostgreSQL)를 그대로 쓴다 — JSONB·timestamptz 경로도 시험한다."""
    defaults: dict[str, object] = {
        "seed_sample_data": False,
        "rest_area_collection_enabled": True,
        "data_go_kr_service_key": SECRET,
    }
    return test_settings.model_copy(update=defaults | values)


def _area(index: int, *, renamed: bool = False, phone: bool = True) -> RestArea:
    """`renamed=True`는 사고 모양: 원천이 필드 이름을 바꿔 파서가 노선·방향·주유/LPG/전기충전 여부를 None으로 준다."""
    return RestArea(
        name=f"휴게소{index}",
        route_name=None if renamed else "경부선",
        direction=None if renamed else f"방향{index}",
        lat=37.0 + index / 1000,
        lon=127.0,
        has_gas_station=None if renamed else True,
        has_lpg_station=None if renamed else False,
        has_ev_charger=None if renamed else True,
        phone_number="02-0000-0000" if phone else None,
        reference_date=date(2026, 9, 1),
        raw={"entrpsNm": f"휴게소{index}"},
    )


def _client_factory(batches: list[tuple[RestArea, ...]] | list[BaseException]):
    """호출마다 다음 배치를 돌려주는(또는 예외를 던지는) 가짜 krex 클라이언트."""
    queue = list(batches)

    def factory(**_kwargs):
        async def list_all(**_params):
            item = queue.pop(0)
            if isinstance(item, BaseException):
                raise item
            return SimpleNamespace(items=item, total_count=len(item))

        async def close() -> None:
            return None

        return SimpleNamespace(restarea=SimpleNamespace(list_all=list_all), aclose=close)

    return factory


def _good(count: int = 10, *, phone: int | None = None) -> tuple[RestArea, ...]:
    phone = count if phone is None else phone
    return tuple(_area(index, phone=index < phone) for index in range(count))


def _incident(count: int = 10) -> tuple[RestArea, ...]:
    # 자연키(name::route::direction)가 바뀌어 새 행으로 들어온다 — 운영 사고와 같다(그날 배치의 행만 잰다).
    return tuple(_area(index, renamed=True) for index in range(count))


async def _collect_all(settings: Settings, batches) -> tuple[list[dict], list[CollectionRun], object]:
    engine, session_factory = create_engine_and_session_factory(settings.database_url)
    await init_database(engine)
    service = RestAreaCollectionService(settings, client_factory=_client_factory(batches))
    results = []
    for _ in batches:
        async with session_factory() as session:
            try:
                results.append(await service.collect_references(session))
            except Exception as exc:  # noqa: BLE001 — 차단·스키마 변화 테스트가 예외를 따로 확인한다
                results.append({"raised": exc})
    async with session_factory() as session:
        runs = list((await session.scalars(select(CollectionRun).order_by(CollectionRun.id))).all())
    return results, runs, (engine, session_factory)


def test_incident_shape_on_first_run_is_degraded_but_still_stored(test_settings: Settings, caplog) -> None:
    """이력이 없어도(배포 첫날) 선언 필드 100% null은 degraded다 — 이번 사고를 첫날 잡았을 규칙."""
    settings = _settings(test_settings)

    async def run():
        results, runs, (engine, session_factory) = await _collect_all(settings, [_incident()])
        async with session_factory() as session:
            rows = (await session.scalars(select(RestAreaReference))).all()
        await engine.dispose()
        return results, runs, rows

    with caplog.at_level(logging.WARNING, logger="app.services.field_completeness"):
        results, runs, rows = asyncio.run(run())
    result = results[0]
    assert result["status"] == "success"  # 기본은 export를 막지 않는다
    assert result["field_completeness_status"] == "degraded"
    assert set(result["field_completeness_degraded"]) == {
        "route_name:all_null", "direction:all_null", "has_gas_station:all_null", "has_lpg_station:all_null",
        "has_ev_charger:all_null"}
    assert len(rows) == 10
    report = runs[0].field_completeness[REST_AREA_SOURCE]
    assert report["status"] == "degraded"
    assert report["fields"]["route_name"] == {"populated": 0, "total": 10, "ratio": 0.0}
    assert report["fields"]["latitude"]["ratio"] == 1.0
    assert "route_name" not in report["baseline"] and report["baseline"]["latitude"] == 1.0
    assert any(DEGRADED_EVENT in record.getMessage() and "route_name all_null" in record.getMessage()
               for record in caplog.records)


def test_incident_after_healthy_history_is_degraded_and_recovery_keeps_baseline(test_settings: Settings) -> None:
    settings = _settings(test_settings)

    async def run():
        results, runs, (engine, _factory) = await _collect_all(settings, [_good(), _incident(), _good()])
        await engine.dispose()
        return results, runs

    results, runs = asyncio.run(run())
    assert [result["field_completeness_status"] for result in results] == ["ok", "degraded", "ok"]
    assert [run.status for run in runs] == ["success", "success", "success"]
    first, second, third = (run.field_completeness[REST_AREA_SOURCE] for run in runs)
    assert first["baseline_run_id"] is None and first["baseline"]["route_name"] == 1.0
    assert second["baseline_run_id"] == runs[0].id
    # 직전 기준선이 채워져 있었어도 100% null은 all_null로 보고한다(규칙이 더 구체적이다).
    assert {item["field"]: (item["rule"], item["baseline"]) for item in second["degraded"]}["route_name"] == ("all_null", 1.0)
    # degraded 실행은 그 필드의 기준선을 바꾸지 않는다 → 회복 실행은 원래 기준선(1.0)과 비교된다.
    assert second["baseline"]["route_name"] == 1.0
    assert third["baseline_run_id"] == runs[1].id and third["degraded"] == []


def test_partial_drop_stays_degraded_until_it_recovers(test_settings: Settings) -> None:
    """채움률이 기준선보다 설정값 넘게 떨어진 상태가 이어지면 매 실행 degraded다(경보가 조용히 풀리지 않는다)."""
    settings = _settings(test_settings, collection_field_completeness_max_drop=0.3)

    async def run():
        results, _runs, (engine, _factory) = await _collect_all(
            settings, [_good(10), _good(10, phone=5), _good(10, phone=5), _good(10, phone=9)])
        await engine.dispose()
        return results

    results = asyncio.run(run())
    assert [result["field_completeness_status"] for result in results] == ["ok", "degraded", "degraded", "ok"]
    assert results[1]["field_completeness_degraded"] == ["phone_number:dropped"]


def test_blocking_mode_refuses_degraded_batch_and_keeps_previous_rows(test_settings: Settings) -> None:
    settings = _settings(test_settings, collection_field_completeness_blocking=True)
    healthy = (_area(0),)
    # 같은 자연키로 노선·방향만 남기고 주유/LPG/전기충전 여부가 비는 배치(되돌려졌는지 같은 행으로 확인).
    broken = (RestArea(name="휴게소0", route_name="경부선", direction="방향0", lat=37.0, lon=127.0,
                       has_gas_station=None, has_lpg_station=None, has_ev_charger=None, phone_number="02-0000-0000",
                       reference_date=date(2026, 9, 1), raw={}),)

    async def run():
        results, runs, (engine, session_factory) = await _collect_all(settings, [healthy, broken])
        async with session_factory() as session:
            row = await session.scalar(select(RestAreaReference))
            state = await session.scalar(select(TransportCollectionState).where(
                TransportCollectionState.source == REST_AREA_SOURCE))
            snapshot = (row.has_gas_station, row.last_seen_at, state.last_error, state.last_success_at)
        await engine.dispose()
        return results, runs, snapshot

    results, runs, (has_gas, last_seen, last_error, last_success) = asyncio.run(run())
    assert results[0]["status"] == "success"
    assert isinstance(results[1]["raised"], FieldCompletenessDegradedError)
    assert [run.status for run in runs] == ["success", "failed"]
    assert runs[1].error_message.startswith("FieldCompletenessDegradedError: krex_rest_area: field completeness degraded")
    assert "has_gas_station all_null" in runs[1].error_message
    assert runs[1].field_completeness is None  # 되돌린 transaction의 보고서는 남지 않는다(문장이 기록이다)
    assert last_error == runs[1].error_message
    assert has_gas is True  # 직전 성공 집합 유지
    assert last_seen == last_success


def test_schema_drift_exception_is_recorded_as_failed_run_with_redacted_message(test_settings: Settings) -> None:
    """provider 라이브러리의 스키마 변화 예외는 실패 실행과 (가린) 문장으로 남고 Dagster로 다시 던져진다."""

    class KrexSchemaDriftError(KrexParseError):  # 라이브러리에 곧 들어올 예외의 모양(KrexError 하위)
        pass

    settings = _settings(test_settings)
    drift = KrexSchemaDriftError(
        f"restarea.list_all: expected fields missing: routeNm, directionContent (serviceKey={SECRET})",
        url=f"https://apis.data.go.kr/x?serviceKey={SECRET}", params={"serviceKey": SECRET})

    async def run():
        results, runs, (engine, session_factory) = await _collect_all(settings, [drift])
        async with session_factory() as session:
            state = await session.scalar(select(TransportCollectionState).where(
                TransportCollectionState.source == REST_AREA_SOURCE))
            last_error = state.last_error
        await engine.dispose()
        return results, runs, last_error

    results, runs, last_error = asyncio.run(run())
    assert results[0]["raised"] is drift
    assert runs[0].status == "failed" and runs[0].finished_at is not None
    assert runs[0].error_message.startswith(
        "KrexSchemaDriftError: restarea.list_all: expected fields missing: routeNm, directionContent")
    assert SECRET not in runs[0].error_message
    assert last_error == runs[0].error_message


def test_safe_error_message_keeps_type_only_for_untrusted_exceptions(test_settings: Settings) -> None:
    settings = _settings(test_settings, kex_ex_api_key="ex-secret-key-xyz")
    assert safe_error_message(RuntimeError(f"GET https://x/?serviceKey={SECRET}"), settings) == "RuntimeError"
    message = safe_error_message(KrexParseError("bad row ex-secret-key-xyz " + "x" * 900), settings)
    assert "ex-secret-key-xyz" not in message and len(message) == 500 and message.endswith("...")


def test_provider_status_surfaces_degraded_completeness(test_settings: Settings) -> None:
    from app.services.provider_status import provider_status

    settings = _settings(test_settings)

    async def run():
        _results, _runs, (engine, session_factory) = await _collect_all(settings, [_good(), _incident()])
        async with session_factory() as session:
            response = await provider_status(session, settings)
        await engine.dispose()
        return {item.source: item for item in response.items}

    items = asyncio.run(run())
    item = items[REST_AREA_SOURCE]
    assert item.status == "success"
    assert item.field_completeness_status == "degraded"
    assert item.error_code == "field_completeness_degraded"
    assert "route_name:all_null" in item.degraded_fields
    assert items["krex_rest_area_fuel"].field_completeness_status is None  # 수집 이력 없음


# --- Dagster 경보 ----------------------------------------------------------------------------------------------------


class _Context:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.tags: dict[str, str] = {}
        self.outputs: list[dict] = []
        self.run_id = "run-1"
        self.log = SimpleNamespace(error=self.errors.append, warning=lambda _line: None)
        self.instance = SimpleNamespace(add_run_tags=lambda _run, tags: self.tags.update(tags),
                                        get_run_by_id=lambda _run: SimpleNamespace(tags=dict(self.tags)))

    def add_output_metadata(self, metadata: dict) -> None:
        self.outputs.append(metadata)


def test_dagster_marks_degraded_run_partial_with_alert_line_and_tag() -> None:
    from app.dagster.definitions import FIELD_COMPLETENESS_TAG, _apply_field_completeness, _emit_field_completeness

    context = _Context()
    result = {"status": "success", "run_id": 7, "field_completeness_status": "degraded",
              "field_completeness_degraded": ["route_name:all_null"]}
    assert _emit_field_completeness(context, result) is result
    assert context.outputs == [{"status": "success", "field_completeness_status": "degraded",
                                "field_completeness_degraded": "route_name:all_null", "collection_outcome": "partial",
                                "error_code": DEGRADED_ERROR_CODE}]
    assert json.loads(context.errors[0]) == {"event": DEGRADED_EVENT, "collection_run_id": 7,
                                             "fields": ["route_name:all_null"]}
    assert context.tags == {FIELD_COMPLETENESS_TAG: "degraded", "kortravel/collection-outcome": "partial"}

    # 이미 다른 오류 코드가 있으면(통계 발행 지연) 그 코드를 유지한다.
    metadata = _apply_field_completeness(_Context(), result, {"collection_outcome": "partial",
                                                             "error_code": "DERIVED_CACHE_DEFERRED"})
    assert metadata["error_code"] == "DERIVED_CACHE_DEFERRED" and metadata["field_completeness_status"] == "degraded"


def test_dagster_ok_completeness_is_metadata_only() -> None:
    from app.dagster.definitions import _emit_field_completeness

    context = _Context()
    _emit_field_completeness(context, {"status": "success", "field_completeness_status": "ok",
                                       "field_completeness_degraded": []})
    assert context.outputs == [{"status": "success", "field_completeness_status": "ok"}]
    assert context.errors == [] and context.tags == {}
    # 게이트를 쓰지 않는 결과(건너뜀 등)는 아무것도 남기지 않는다.
    context = _Context()
    _emit_field_completeness(context, {"status": "skipped"})
    assert context.outputs == []


@pytest.mark.parametrize("value", [0.0, 1.5])
def test_max_drop_setting_is_bounded(value: float) -> None:
    with pytest.raises(ValueError):
        Settings(database_url="sqlite+aiosqlite:///:memory:", collection_field_completeness_max_drop=value)
