"""공항 하나의 출발 상태와 공항버스. 저장된 값만 읽고 제공기관을 부르지 않는다."""

from fastapi import APIRouter, Depends, Path, Request
from sqlalchemy import select

from app.core.export_guard import ExportDeadlineRoute
from app.core.problems import ProblemCode, coded_not_found, unavailable
from app.core.time_utils import serialize_utc
from app.models import MobilityRecord as Record
from app.schemas import AirportBusResponse, AirportDepartureResponse
from app.services import airport_departure

_NO_HISTORY = "아직 수집된 자료가 없습니다."
_CODE = Path(min_length=3, max_length=3, pattern="^[A-Za-z]{3}$", description="공항 IATA 코드")


def build_airport_departure_router(get_db, *, export: bool = False) -> APIRouter:
    router = APIRouter(route_class=ExportDeadlineRoute) if export else APIRouter()

    @router.get("/airports/{airport_code}/departure", response_model=AirportDepartureResponse)
    async def departure(request: Request, airport_code: str = _CODE, session=Depends(get_db)):
        """출발 혼잡도, 구간별 소요시간, 출국장 대기. 값마다 기준 시각과 오래됨을 함께 준다."""
        code = airport_code.upper()
        if code not in airport_departure.AIRPORTS:
            return coded_not_found(request, "AIRPORT_DEPARTURE_UNSUPPORTED", "출발 혼잡 자료가 없는 공항입니다.")
        found = await airport_departure.airport_status(session, code)
        if found is None:
            raise unavailable(ProblemCode.EXPORT_NO_HISTORY, _NO_HISTORY)
        return found

    @router.get("/airports/{airport_code}/buses", response_model=AirportBusResponse)
    async def buses(request: Request, airport_code: str = _CODE, session=Depends(get_db)):
        """공항버스 노선. 시각과 운행 간격은 제공기관이 적은 글 그대로다."""
        code = airport_code.upper()
        collected = await session.scalar(select(Record.collected_at).where(
            Record.dataset == "airport-bus", Record.ordinal == 0))
        if collected is None:
            raise unavailable(ProblemCode.EXPORT_NO_HISTORY, _NO_HISTORY)
        items = list(await session.scalars(select(Record.payload).where(
            Record.dataset == "airport-bus", Record.payload["airport_code"].as_string() == code,
        ).order_by(Record.ordinal)))
        if not items:
            return coded_not_found(request, "AIRPORT_BUS_NOT_FOUND", "버스 노선이 없는 공항입니다.")
        return dict(airport_code=code, source="15158690", provider="한국공항공사",
                    collected_at=serialize_utc(collected), items=items)

    return router
