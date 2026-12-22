"""여러 날에 나눠 받는 교통 자료의 이어받기.

끝난 단계(또는 선박 하나)를 바로 commit해 두고, 다음 실행은 남은 것만 부른다. 게시는 모든 단계가 끝난 뒤 한 번에 하고 같은
트랜잭션에서 저장본을 지운다. 그래서 공개 자료는 언제나 이전 완성본이거나 새 완성본이다.
"""

from datetime import datetime, timedelta

from sqlalchemy import delete, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.time_utils import SEOUL_TZ, now_utc, serialize_utc
from app.models import MobilityCheckpoint as Checkpoint
from app.models import ProviderDailyCalls

#: 이보다 오래된 저장본은 버리고 처음부터 받는다. 오래된 단계와 새 단계를 섞지 않기 위해서다.
MAX_AGE = {
    "parking-live": timedelta(days=3),
    "ferry": timedelta(days=5),
    "specs": timedelta(days=7),
}
#: 한 행에 담는 원소 수. 주차 시설은 약 9만 건이라 JSON 하나로 두지 않는다.
CHUNK = 2000
_DONE = "done"


class DailyLimitReached(RuntimeError):
    """설정한 하루 호출 수를 다 썼다. 공급자를 더 부르지 않는다."""


class CollectionIncomplete(RuntimeError):
    """하루 한도 때문에 멈췄다. 받은 것은 저장했고 다음 실행이 이어받는다."""

    def __init__(self, stage: str, done: int, total: int) -> None:
        super().__init__(f"{stage} {done}/{total}")
        self.stage, self.done, self.total = stage, done, total


async def reserve_call(factory, operation: str, limit: int) -> None:
    """KST 하루 호출 수를 부르기 전에 센다. 같은 API를 쓰는 작업은 합쳐서 센다."""
    day = now_utc().astimezone(SEOUL_TZ).date()
    async with factory.begin() as session:
        dialect_insert = pg_insert if session.bind.dialect.name == "postgresql" else sqlite_insert
        calls = await session.scalar(
            dialect_insert(ProviderDailyCalls).values(day=day, operation=operation, calls=1)
            .on_conflict_do_update(
                index_elements=["day", "operation"],
                set_={"calls": ProviderDailyCalls.calls + 1},
                where=ProviderDailyCalls.calls < limit,
            ).returning(ProviderDailyCalls.calls)
        )
    if calls is None:
        raise DailyLimitReached(operation)


class Progress:
    """한 회차의 저장본. `factory`가 없으면 메모리에만 둔다(미리보기·단위 시험)."""

    def __init__(self, dataset: str, started_at: datetime, factory=None, check_owner=None) -> None:
        self.dataset, self.started_at = dataset, started_at
        self.factory, self.check_owner = factory, check_owner
        #: 이전 KST 날짜에 시작한 회차를 이어받는 중인가.
        self.resumed = False
        self.stages: dict[str, dict[str, object]] = {}

    @classmethod
    async def open(cls, factory, dataset: str, at: datetime, check_owner=None) -> "Progress":
        async with factory.begin() as session:
            started = await session.scalar(
                select(Checkpoint.started_at).where(Checkpoint.dataset == dataset).order_by(Checkpoint.started_at).limit(1)
            )
            if started is not None and at - serialize_utc(started) > MAX_AGE[dataset]:
                await session.execute(delete(Checkpoint).where(Checkpoint.dataset == dataset))
                started = None
            self = cls(dataset, serialize_utc(started) if started else at, factory, check_owner)
            self.resumed = self.started_at.astimezone(SEOUL_TZ).date() < at.astimezone(SEOUL_TZ).date()
            for row in await session.scalars(select(Checkpoint).where(Checkpoint.dataset == dataset)):
                self.stages.setdefault(row.stage, {})[row.item] = row.payload
        return self

    async def _save(self, stage: str, values: dict[str, object]) -> None:
        if self.factory is not None:
            async with self.factory.begin() as session:
                await session.execute(insert(Checkpoint), [
                    dict(dataset=self.dataset, stage=stage, item=item, started_at=self.started_at, payload=payload)
                    for item, payload in values.items()
                ])
                # 종료된 실행이 새 실행의 저장본에 섞이지 않게 commit 전에 다시 확인한다.
                if self.check_owner is not None:
                    self.check_owner()
        self.stages.setdefault(stage, {}).update(values)

    async def stage(self, name: str, fetch) -> list:
        """단계 전체를 한 번에 저장한다. 이미 끝난 단계는 부르지 않는다."""
        saved = self.stages.get(name, {})
        if _DONE in saved:
            return [row for index in range(saved[_DONE]) for row in saved[f"{index:05d}"]]
        rows = list(await fetch())
        chunks = [rows[start:start + CHUNK] for start in range(0, len(rows), CHUNK)]
        await self._save(name, {**{f"{index:05d}": chunk for index, chunk in enumerate(chunks)}, _DONE: len(chunks)})
        return rows

    async def each(self, name: str, items: list[str], fetch, *, quota: type[Exception]) -> list:
        """항목마다 저장한다. `fetch(순번, 항목)`이 하루 한도로 멈추면 받은 만큼 남기고 끝낸다.

        공급자가 한도 오류(`quota`)를 냈는데 이번에 하나도 받지 못했으면 그대로 실패로 둔다. 매일 같은 자리에서 막히는
        것을 "이어받는 중"으로 숨기지 않기 위해서다.
        """
        rows, fresh = [], 0
        for ordinal, item in enumerate(items, 1):
            saved = self.stages.get(name, {})
            if item not in saved:
                try:
                    batch = list(await fetch(ordinal, item))
                except (DailyLimitReached, quota) as error:
                    if isinstance(error, quota) and not fresh:
                        raise
                    raise CollectionIncomplete(name, sum(x in saved for x in items), len(items)) from None
                await self._save(name, {item: batch})
                fresh += 1
                saved = self.stages[name]
            rows.extend(saved[item])
        return rows

    async def clear(self, session) -> None:
        await session.execute(delete(Checkpoint).where(Checkpoint.dataset == self.dataset))
