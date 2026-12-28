"""조회된 일반철도 경로의 예정 시간표를 한국 날짜 기준 3일마다 갱신한다."""
import json
from asyncio import sleep
from datetime import date, timedelta

from datagokr import DataGoKrClient
from datagokr.exceptions import ApiErrorResponse
from sqlalchemy import func, select, text

from app.core.time_utils import now_utc, serialize_utc, to_seoul
from app.models import CollectionRun, GeneralRailQuerySnapshot
from app.schemas import GeneralRailTimetableResponse, GeneralRailTrip
from app.services.general_rail_storage import save_general_rail
from app.services.rail_cadence import GENERAL_TIMETABLE_INTERVAL, next_rail_due_at, next_timetable_due_at
from app.services.schema_drift import SOURCE_SCHEMA_DRIFT, is_schema_drift_error, provider_secrets, run_error_message

TRIGGER = "dagster_general_rail_timetable"


# 공공데이터포털의 응용·DB·시간 초과 오류만 재시도한다. 미등록 코드는 공유 실행 기록에 싣지 않는다.
_TRANSIENT_CODES = {"01", "02", "04"}
_PUBLIC_CODES = _TRANSIENT_CODES | {"10", "11", "12", "20", "21", "22", "30", "31", "32", "33", "99"}


class GeneralRailCollectionService:
    def __init__(self, settings, *, client_factory=DataGoKrClient):
        self.settings, self.client_factory = settings, client_factory

    async def collect(self, session):
        if not self.settings.data_go_kr_service_key:
            return {"status": "skipped", "reason": "TAGO is unconfigured"}
        engine = session.bind
        async with engine.connect() as connection:
            pg = engine.dialect.name == "postgresql"
            acquired = not pg or await connection.scalar(text("SELECT pg_try_advisory_lock(hashtext('transport:general_rail_daily'))"))
            if not acquired:
                return {"status": "skipped", "reason": "another rail refresh is active"}
            try:
                return await self._collect(session)
            finally:
                if pg:
                    await connection.execute(text("SELECT pg_advisory_unlock(hashtext('transport:general_rail_daily'))"))

    async def _collect(self, session):
        now = now_utc()
        today = to_seoul(now).date()
        latest, success = (await session.execute(
            select(
                func.max(CollectionRun.started_at),
                func.max(func.coalesce(CollectionRun.finished_at, CollectionRun.started_at)).filter(
                    CollectionRun.status == "success"
                ),
            ).where(CollectionRun.trigger == TRIGGER, CollectionRun.status != "skipped")
        )).one()
        if latest and now < next_timetable_due_at(latest, success):
            return {"status": "skipped", "reason": "general rail timetable is not due"}
        saved = list((await session.scalars(select(GeneralRailQuerySnapshot).where(
            GeneralRailQuerySnapshot.operation == "timetable").order_by(GeneralRailQuerySnapshot.fetched_at))).all())
        routes = {}
        for row in saved:
            departure, arrival, day, grade = json.loads(row.request_key)
            day = max(date.fromisoformat(day), today)
            if day > today + timedelta(days=9):
                continue
            key = json.dumps([departure, arrival, day.isoformat(), grade], separators=(",", ":"))
            routes.setdefault(key, (departure, arrival, day, grade))
        run = CollectionRun(trigger=TRIGGER, status="running", started_at=now)
        session.add(run)
        await session.commit()
        run_id = run.id
        due = []
        for key, route in routes.items():
            previous = await session.get(GeneralRailQuerySnapshot, ("timetable", key))
            if previous is None or now >= next_rail_due_at(previous.fetched_at, GENERAL_TIMETABLE_INTERVAL):
                due.append((serialize_utc(previous.fetched_at) if previous else now - timedelta(days=100), key, route))
        due.sort(key=lambda item: (item[0], item[1]))
        count = 0
        drift = False
        provider_code = None
        retry_available = True
        try:
            async with self.client_factory(api_key=self.settings.data_go_kr_service_key,
                    timeout=self.settings.api_timeout_seconds, max_rps=1) as client:
                for _, key, (departure, arrival, day, grade) in due[:64]:
                    params = {
                        "departure_station_id": departure, "arrival_station_id": arrival,
                        "departure_date": day, "train_grade_code": grade, "num_of_rows": 1000,
                    }
                    try:
                        page = await client.train.timetable_list(**params)
                    except ApiErrorResponse as exc:
                        # 전체 실행에서 추가 호출은 한 번만 허용한다. 이미 저장한 경로는 다시 조회하지 않는다.
                        if not retry_available or exc.code not in _TRANSIENT_CODES:
                            raise
                        retry_available = False
                        await sleep(2)
                        page = await client.train.timetable_list(**params)
                    response = GeneralRailTimetableResponse(fetched_at=now_utc(), service_date=day,
                        departure_station_id=departure, arrival_station_id=arrival, total=page.total_count,
                        truncated=page.total_count is None or page.total_count > len(page.items),
                        items=[GeneralRailTrip(train_number=row.train_number, grade_name=row.grade_name,
                            departure_station_name=row.dep_place_name, arrival_station_name=row.arr_place_name,
                            departure_planned_time=row.dep_planned_time, arrival_planned_time=row.arr_planned_time,
                            adult_fare=row.adult_charge) for row in page.items])
                    await save_general_rail(session, "timetable", key, response)
                    count += 1
            run.status = "success"
        except Exception as exc:
            await session.rollback()
            run = await session.get(CollectionRun, run_id)
            run.status, run.error_message = "failed", run_error_message(exc, secrets=provider_secrets(self.settings))
            drift = is_schema_drift_error(exc)
            if isinstance(exc, ApiErrorResponse):
                provider_code = exc.code if exc.code in _PUBLIC_CODES else "unknown"
            # 이미 정상 저장한 시간표는 보존하고 URL·키를 예외에 포함하지 않는다.
        run.finished_at = now_utc()
        await session.commit()
        return {"status": run.status, "stored_route_count": count, "deferred_route_count": max(0, len(due)-64),
                **({"provider_result_code": provider_code} if provider_code else {}),
                **({"error_code": SOURCE_SCHEMA_DRIFT} if run.status == "failed" and drift else {})}
