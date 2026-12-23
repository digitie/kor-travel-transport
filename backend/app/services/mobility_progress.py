"""여러 날에 나눠 받는 교통 자료의 이어받기.

끝난 단계(또는 선박 하나의 스케줄)를 바로 commit해 두고, 다음 실행은 남은 것만 부른다. 게시는 모든 단계가 끝난 뒤 한 번에 하고 같은
트랜잭션에서 저장본을 지운다. 그래서 공개 자료는 언제나 이전 완성본이거나 새 완성본이다.
"""

from datetime import datetime, timedelta

from sqlalchemy import delete, insert, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.core.time_utils import SEOUL_TZ, now_utc, serialize_utc
from app.models import MobilityCheckpoint as Checkpoint
from app.models import MobilityRecord as Record
from app.models import ProviderDailyCalls

#: 이보다 오래된 저장본은 버리고 처음부터 받는다. 오래된 단계와 새 단계를 섞지 않기 위해서다.
#: 첫 회차에 시작한 저장본이 그달 마지막 회차까지는 남는 길이다(`MOBILITY_CRONS`).
MAX_AGE = {
    "parking-live": timedelta(days=4),
    "ferry": timedelta(days=7),
}
#: 한 행에 담는 원소 수. 주차 시설은 약 9만 건이라 JSON 하나로 두지 않는다.
CHUNK = 2000
_DONE = "done"
#: 한 실행에서 건너뛰는 항목 수. 한 항목의 잘못된 응답이 뒤의 항목을 막지 않게 하되, 모두 실패하는 날 호출을 다 쓰지 않는다.
ITEM_FAILURES = 3


class DailyLimitReached(RuntimeError):
    """설정한 하루 호출 수를 다 썼다. 공급자를 더 부르지 않는다."""


class CollectionIncomplete(RuntimeError):
    """하루 한도 때문에 멈췄다. 받은 것은 저장했고 다음 실행이 이어받는다."""

    def __init__(self, stage: str, done: int, total: int) -> None:
        super().__init__(f"{stage} {done}/{total}")
        self.stage, self.done, self.total = stage, done, total


class CollectionRestart(CollectionIncomplete):
    """받은 것이 게시할 만하지 않다. 저장본을 버리고 다음 실행이 그날 기준으로 처음부터 받는다."""


async def reserve_call(factory, operation: str, limit: int) -> int:
    """KST 하루 호출 수를 부르기 전에 세고 이번 호출까지의 수를 준다. 같은 API를 쓰는 작업은 합쳐서 센다."""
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
    return calls


async def _resumable_start(session, dataset: str, at: datetime) -> datetime | None:
    """이어받을 저장본의 시작 시각. 오래됐거나 게시된 세대보다 새롭지 않은 저장본은 게시할 수 없으므로 없는 것으로 본다."""
    started = await session.scalar(
        select(Checkpoint.started_at).where(Checkpoint.dataset == dataset).order_by(Checkpoint.started_at).limit(1)
    )
    if started is None or at - serialize_utc(started) > MAX_AGE[dataset]:
        return None
    published = await session.scalar(select(Record.collected_at).where(Record.dataset == dataset, Record.ordinal == 0))
    if published is not None and serialize_utc(published) >= serialize_utc(started):
        return None
    return serialize_utc(started)


async def pending(factory, dataset: str, at: datetime) -> bool:
    """이어받을 저장본이 있는가. 이달 자료를 게시한 뒤 수동으로 다시 받다 멈춘 회차도 정기 실행이 끝내게 한다."""
    async with factory() as session:
        return await _resumable_start(session, dataset, at) is not None


class Progress:
    """한 회차의 저장본. `factory`가 없으면 메모리에만 둔다(미리보기·단위 시험)."""

    def __init__(self, dataset: str, started_at: datetime, factory=None, check_owner=None) -> None:
        self.dataset, self.started_at = dataset, started_at
        self.factory, self.check_owner = factory, check_owner
        #: 이전 KST 날짜에 시작한 회차를 이어받는 중인가.
        self.resumed = False
        #: 이번 실행에서 잘못된 응답으로 받지 못한 항목 수.
        self.failed = 0
        self.stages: dict[str, dict[str, object]] = {}

    @classmethod
    async def open(cls, factory, dataset: str, at: datetime, check_owner=None) -> "Progress":
        async with factory.begin() as session:
            started = await _resumable_start(session, dataset, at)
            if started is None:
                await session.execute(delete(Checkpoint).where(Checkpoint.dataset == dataset))
            self = cls(dataset, started or at, factory, check_owner)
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
        """단계 전체를 한 번에 저장한다. 이미 끝난 단계는 부르지 않는다.

        검증은 `fetch` 안에서 끝낸다. 저장한 뒤에 거절하면 다음 실행도 같은 저장본에서 계속 실패한다.
        """
        saved = self.stages.get(name, {})
        if _DONE in saved:
            return [row for index in range(saved[_DONE]) for row in saved[f"{index:05d}"]]
        rows = list(await fetch())
        chunks = [rows[start:start + CHUNK] for start in range(0, len(rows), CHUNK)]
        await self._save(name, {**{f"{index:05d}": chunk for index, chunk in enumerate(chunks)}, _DONE: len(chunks)})
        return rows

    async def each(
        self, name: str, items: list[str], fetch, *, quota: type[Exception], skip: tuple[type[Exception], ...] = (),
    ) -> list:
        """항목마다 저장한다. `fetch(순번, 항목)`이 하루 한도로 멈추면 받은 만큼 남기고 끝낸다.

        공급자가 한도 오류(`quota`)를 냈는데 이번에 하나도 받지 못했으면 그대로 실패로 둔다. 매일 같은 자리에서 막히는
        것을 "이어받는 중"으로 숨기지 않기 위해서다.

        `skip` 오류가 난 항목은 건너뛰고 뒤의 항목을 받은 다음 실패로 끝낸다. 다음 실행은 그 항목만 다시 부른다.
        """
        rows, fresh, failures = [], 0, []
        for ordinal, item in enumerate(items, 1):
            saved = self.stages.get(name, {})
            if item not in saved:
                try:
                    batch = list(await fetch(ordinal, item))
                except (DailyLimitReached, quota) as error:
                    if isinstance(error, quota) and not fresh:
                        raise
                    raise CollectionIncomplete(name, sum(x in saved for x in items), len(items)) from None
                except skip as error:
                    failures.append(error)
                    self.failed += 1
                    if len(failures) > ITEM_FAILURES:
                        raise
                    continue
                await self._save(name, {item: batch})
                fresh += 1
                saved = self.stages[name]
            rows.extend(saved[item])
        if failures:
            raise failures[0]
        return rows

    async def clear(self, session) -> None:
        await session.execute(delete(Checkpoint).where(Checkpoint.dataset == self.dataset))

    async def discard(self) -> None:
        if self.factory is not None:
            async with self.factory.begin() as session:
                await self.clear(session)
                if self.check_owner is not None:
                    self.check_owner()
        self.stages.clear()
