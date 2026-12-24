"""원천 주소·정방향 좌표를 보존하며 Geo 없이 파생 주소를 갱신한다."""
from datetime import UTC, datetime, timedelta

from kortravelcommon.reverse_address import (
    AddressResolver,
    DatabaseAddressSource,
    refresh_reverse_addresses,
)
from sqlalchemy import String, cast, create_engine, insert, literal, select

from app.core.config import Settings
from app.models import (
    Base,
    BusTerminalReference,
    FerryPort,
    FuelStation,
    RailStationReference,
    RestAreaReference,
)
from app.services.address_refresh import address_source, address_targets, run_address_refresh


class Resolver(AddressResolver):
    provider_id = "vworld-kakao-reverse-v1"

    def reverse(self, target):
        return {"provider": "fixture", "address": {"full": "변경 주소"}, "region": {"sido": "새 지역"}}


def test_transport_coordinate_sources_keep_original_fields(tmp_path):
    url = "sqlite:///" + str(tmp_path / "address.db")
    settings = Settings(_env_file=None, database_url=url)
    engine = create_engine(url)
    tables = [model.__table__ for model in (FuelStation, BusTerminalReference, FerryPort, RailStationReference, RestAreaReference)]
    tables.extend([Base.metadata.tables["reverse_address_entries"], Base.metadata.tables["reverse_address_control"]])
    Base.metadata.create_all(engine, tables=tables)
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(insert(FuelStation), {
            "id": 1, "source": "fixture", "identity_key": "a", "name": "주유소",
            "address": "원천 주소", "longitude": 127, "latitude": 37,
            "query_level": "sigungu", "sido_value": "11", "sido_name": "검색 문맥",
            "sigungu_value": "11000", "sigungu_name": "검색 지역",
            "source_kinds": [], "first_seen_at": now, "last_seen_at": now,
        })
    try:
        result = run_address_refresh(settings, force=True, resolver=Resolver())
        assert result["requests"] == 1
        with address_source(settings) as source:
            assert source.summary()["total"] == 1
            assert source.sample()[0]["target_key"] == "fuel_station:1"
            assert source.sample()[0]["address"]["full"] == "변경 주소"
        with engine.connect() as conn:
            row = conn.execute(select(FuelStation.__table__)).mappings().one()
        assert row["address"] == "원천 주소"
        assert (row["sido_name"], row["sigungu_name"]) == ("검색 문맥", "검색 지역")
        assert (row["longitude"], row["latitude"]) == (127, 37)
    finally:
        engine.dispose()


def test_admin_summary_is_read_only_and_fail_closed(test_settings, monkeypatch):
    from fastapi.testclient import TestClient
    from kortravelcommon.address_providers import VworldKakaoAddressResolver

    from app.main import create_app

    def no_provider(*args):
        raise AssertionError("상태 조회에서 provider를 호출했습니다.")

    monkeypatch.setattr(VworldKakaoAddressResolver, "reverse", no_provider)
    settings = test_settings.model_copy(update={"transport_admin_write_token": "aDm5-" * 8,
                                               "vworld_api_key": "private-provider-key"})
    with TestClient(create_app(settings)) as client:
        path = "/v1/transport/admin/address-refresh"
        assert client.get(path).status_code == 404
        result = client.get(path, headers={"x-transport-admin-token": "aDm5-" * 8})
        assert result.status_code == 200
        assert result.json()["refresh_months"] == 6
        assert result.json()["configured"] is True
        assert "private-provider-key" not in result.text


class RecordingResolver(Resolver):
    def __init__(self):
        self.calls = []

    def reverse(self, target):
        self.calls.append(target.key)
        return super().reverse(target)


def ferry_address_fixture(tmp_path):
    url = "sqlite:///" + str(tmp_path / "ferry-address.db")
    settings = Settings(_env_file=None, database_url=url)
    engine = create_engine(url)
    models = (FuelStation, BusTerminalReference, FerryPort, RailStationReference, RestAreaReference)
    tables = [model.__table__ for model in models]
    tables.extend(Base.metadata.tables[name] for name in ("reverse_address_entries", "reverse_address_control"))
    Base.metadata.create_all(engine, tables=tables)
    now = datetime.now(UTC)
    rows = [
        {"id": i, "source": "data_go_kr_maritime", "port_id": str(i), "port_name": "시험 항구 " + str(i),
         "longitude": 127 + i * 0.1, "latitude": 37 + i * 0.1,
         "location_source": origin, "first_seen_at": now, "last_seen_at": now}
        for i, origin in enumerate(("data_go_kr_port_guideline", "admin_manual", None), start=1)
    ]
    with engine.begin() as conn:
        conn.execute(insert(FerryPort), rows)
    return settings, engine


def test_legacy_ferry_guideline_is_not_reverse_geocoded_and_sources_are_preserved(tmp_path):
    settings, engine = ferry_address_fixture(tmp_path)
    resolver = RecordingResolver()
    try:
        with engine.connect() as conn:
            before = [dict(row) for row in conn.execute(select(FerryPort.__table__)).mappings()]
        result = run_address_refresh(settings, force=True, resolver=resolver)
        assert result["requests"] == 2
        assert set(resolver.calls) == {"ferry_port:2", "ferry_port:3"}
        with address_source(settings) as source:
            assert source.summary()["total"] == 2
            assert {row["target_key"] for row in source.sample()} == {"ferry_port:2", "ferry_port:3"}
            assert source.store.row("ferry_port:1") is None
        with engine.connect() as conn:
            after = [dict(row) for row in conn.execute(select(FerryPort.__table__)).mappings()]
        assert after == before
    finally:
        engine.dispose()


def test_existing_derived_address_for_legacy_ferry_is_hidden(tmp_path):
    settings, engine = ferry_address_fixture(tmp_path)
    try:
        with address_source(settings) as source:
            # 이전 admission으로 저장된 결과를 실제 공통 엔진으로 만든다.
            old_selection = select(
                (literal("ferry_port:") + cast(FerryPort.id, String)).label("target_key"),
                FerryPort.longitude, FerryPort.latitude, FerryPort.port_name.label("display_name"),
            )
            old_source = DatabaseAddressSource(source.store, old_selection)
            refresh_reverse_addresses(
                source.store, Resolver(), old_source.page, old_source.retries,
                pending_failures=old_source.pending_failures, force=True,
            )
            assert source.store.row("ferry_port:1")["status"] == "ok"
            assert {row["target_key"] for row in source.sample()} == {"ferry_port:2", "ferry_port:3"}
            assert source.summary()["total"] == 2
    finally:
        engine.dispose()


def test_legacy_only_result_does_not_set_current_summary_confirmation(tmp_path):
    settings, engine = ferry_address_fixture(tmp_path)
    try:
        with address_source(settings) as source:
            old_selection = select(
                (literal("ferry_port:") + cast(FerryPort.id, String)).label("target_key"),
                FerryPort.longitude, FerryPort.latitude, FerryPort.port_name.label("display_name"),
            ).where(FerryPort.id == 1)
            old_source = DatabaseAddressSource(source.store, old_selection)
            refresh_reverse_addresses(
                source.store, Resolver(), old_source.page, old_source.retries,
                pending_failures=old_source.pending_failures, force=True,
            )
            original = source.store.row("ferry_port:1")
            assert original["status"] == "ok"
            summary = source.summary()
            assert summary["total"] == summary["due"] == 2
            assert summary["items"] == []
            assert summary["last_resolved_at"] is None
            assert source.store.row("ferry_port:1") == original
    finally:
        engine.dispose()


def test_dagster_prepare_budget_reserves_time_and_preserves_fallback(monkeypatch):
    from types import SimpleNamespace

    from app.dagster import address_refresh

    monkeypatch.setattr(address_refresh, "time", SimpleNamespace(time=lambda: 200.0))
    record = SimpleNamespace(
        start_time=150.0, dagster_run=SimpleNamespace(tags={"dagster/max_runtime": "100"})
    )
    context = SimpleNamespace(
        run_id="run", instance=SimpleNamespace(get_run_record_by_id=lambda _: record)
    )
    assert address_refresh._prepare_budget(context, 90.0) == 20.0
    record.start_time = 100.0
    assert address_refresh._prepare_budget(context, 90.0) == 0.0
    record.start_time = None
    assert address_refresh._prepare_budget(context, 90.0) == 90.0


def test_targets_count_what_the_sensor_would_pick(tmp_path):
    url = "sqlite:///" + str(tmp_path / "targets.db")
    settings = Settings(_env_file=None, database_url=url, vworld_api_key="fixture")
    engine = create_engine(url)
    models = (FuelStation, BusTerminalReference, FerryPort, RailStationReference, RestAreaReference)
    entries = Base.metadata.tables["reverse_address_entries"]
    Base.metadata.create_all(engine, tables=[
        *(model.__table__ for model in models), entries, Base.metadata.tables["reverse_address_control"]])
    now = datetime.now(UTC)
    soon, later = now + timedelta(hours=1), now + timedelta(days=90)
    try:
        with engine.begin() as conn:
            conn.execute(insert(BusTerminalReference), [{
                "id": number, "terminal_id": f"t{number}", "terminal_name": "터미널", "service_type": "express", "source": "fixture",
                "longitude": 127, "latitude": 36 + number / 100, "first_seen_at": now, "last_seen_at": now,
            } for number in range(1, 8)])

            def entry(number, **values):
                conn.execute(insert(entries), {
                    "provider_id": Resolver.provider_id, "target_key": f"bus_terminal:{number}", "coordinate_key": "0" * 64,
                    "longitude": 127, "latitude": 36 + number / 100, "status": "ok", "checked_at": now, "failures": 0,
                    "next_refresh_at": later, **values,
                })

            entry(1)  # 아직 때가 되지 않았다
            entry(2, status="error", next_refresh_at=None, next_retry_at=soon)  # 실패해 기다린다
            entry(3, next_refresh_at=now - timedelta(days=1))
            entry(4, latitude=35)  # 확인한 뒤 좌표가 바뀌었다
            entry(5, status="error", next_retry_at=now - timedelta(minutes=1))
            entry(6, provider_id="다른 제공자")
            entry(99)  # 원천에서 사라진 곳
        found = address_targets(settings)
        with address_source(settings) as source:
            summary = source.summary()
        assert (found.count, found.due) == (summary["total"], summary["due"]) == (7, 5)
        assert found.next_check_at == soon
        assert found.none_reason is None
        # 자동 갱신을 끄면 감지기가 스스로 고르는 곳이 없다.
        off = settings.model_copy(update={"address_refresh_auto_enabled": False})
        stopped = address_targets(off)
        assert (stopped.count, stopped.none_reason) == (0, "자동 갱신을 꺼 둠")
        keyless = address_targets(settings.model_copy(update={"vworld_api_key": None, "kakao_rest_api_key": None}))
        assert (keyless.count, keyless.none_reason) == (0, "인증키를 넣지 않음")
        # 꺼 두었어도 수동 갱신이 도는 동안에는 남은 곳을 센다.
        with address_source(off) as source:
            assert source.store.claim("manual", now)
            source.store.prepare("manual", True, now)
        running = address_targets(off)
        assert running.count > 0 and running.none_reason is None
    finally:
        engine.dispose()
