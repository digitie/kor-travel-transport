"""원천별 완성본만 공개한다. 외부 호출은 수집 프로세스에 한정한다."""

import hashlib
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import delete, insert, select

from app.core.export_guard import ExportDeadlineRoute
from app.core.problems import ProblemCode, unavailable
from app.core.time_utils import now_utc, serialize_utc
from app.models import MobilityRecord as Record

Dataset = Literal["parking", "parking-live", "shelters", "ev", "ferry", "forecast", "specs"]


def attach(rows, extra, keys, label):
    index = {}
    for item in extra:
        key = tuple(item.get(k) for k in keys)
        if all(key):
            index[key] = None if key in index else item
    for row in rows:
        row[label] = index.get(tuple(row.get(k) for k in keys))


def match_key(name, address):
    if name and address:
        return hashlib.sha256(f"{name.strip()}\n{address.strip()}".encode()).hexdigest()


async def publish(session, dataset, items, at):
    if not items:
        raise ValueError("빈 수집 결과")
    await session.execute(delete(Record).where(Record.dataset == dataset))
    for start in range(0, len(items), 500):
        batch = []
        for i, item in enumerate(items[start : start + 500], start):
            batch.append(
                dict(
                    dataset=dataset,
                    ordinal=i,
                    collected_at=at,
                    payload=item,
                    match_key=item["provider_id"]
                    if dataset == "ev"
                    else match_key(item.get("name"), item.get("address")),
                    search_text=" ".join(v for v in item.values() if isinstance(v, str)),
                )
            )
        await session.execute(insert(Record.__table__), batch)


def visible(row):
    item = row.payload.copy()
    if row.dataset == "parking-live" and now_utc() - serialize_utc(row.collected_at) > timedelta(minutes=10):
        item.update(available_spaces=None, availability_collected_at=None)
    return item


def mobility_router(get_db, *, export=False):
    router = APIRouter(route_class=ExportDeadlineRoute) if export else APIRouter()

    @router.get("/mobility/{dataset}")
    async def page(
        dataset: Dataset,
        limit: int = Query(100, ge=1, le=1000),
        offset: int = Query(0, ge=0, le=10000000),
        q: str = Query("", max_length=100),
        session=Depends(get_db),
    ):
        if session.bind.dialect.name == "postgresql":
            await session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        at = await session.scalar(
            select(Record.collected_at).where(Record.dataset == dataset, Record.ordinal == 0)
        )
        if at is None:
            raise unavailable(ProblemCode.EXPORT_NO_HISTORY, "아직 수집된 자료가 없습니다.")
        stmt = select(Record).where(Record.dataset == dataset)
        if q.strip():
            stmt = stmt.where(Record.search_text.contains(q.strip(), autoescape=True))
        rows = (await session.scalars(stmt.order_by(Record.ordinal).offset(offset).limit(limit + 1))).all()
        items = [visible(r) for r in rows[:limit]]
        if dataset == "ferry" and items:
            specs = await session.scalars(select(Record.payload).where(Record.dataset == "specs"))
            attach(items, specs, ["vessel_code"], "spec")
        return dict(items=items, collected_at=serialize_utc(at), has_more=len(rows) > limit)

    return router
