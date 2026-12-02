"""수집 배치의 필드 채움률 품질 게이트(2026-12-02 휴게소 필드 이름 변경 사고의 수집기 쪽 방어).

data.go.kr가 휴게소 표준데이터 필드 이름을 바꾼 뒤 provider 라이브러리가 옛 이름을 읽어 `None`을 돌려줬고, 약 6주 동안
`rest_area_references` 215행 전부의 노선·방향·주유/LPG/전기충전 여부가 null이었다. 수집은 매번 "성공"이었다. 행 수 검사
(0건·급감)는 필드 단위 결측을 보지 못한다.

이 모듈은 수집이 **이번 배치로 저장한 행**(`last_seen_at == 수집 시각`)에서 "채워져 있어야 할" 필드마다 non-null 비율을 재고
직전 성공 실행의 기준선과 비교한다. 판정 규칙(세부·임계치: `docs/architecture/collection.md` "필드 채움률 품질 게이트"):

- ``all_null`` — 비어 있지 않은 배치에서 선언 필드가 100% null. 이력 없이도(첫 실행) degraded다.
- ``collapsed`` — 기준선이 :data:`POPULATED_RATIO` 이상이던 필드가 :data:`COLLAPSED_RATIO` 이하로 떨어졌다.
- ``dropped`` — 기준선 대비 채움률이 설정 `collection_field_completeness_max_drop`(절대 비율)보다 더 떨어졌다.

결과는 그 실행의 `collection_runs.field_completeness`(source별 JSON)에 남는다. 기준선은 직전 성공 실행 보고서의
``baseline``이며, degraded로 판정된 필드는 기준선을 갱신하지 않는다 — 한 번 떨어진 값이 다음 실행의 새 기준이 되어 경보가
조용히 풀리지 않게 한다. 기본은 기록·경보만 하고(export를 막지 않는다), `collection_field_completeness_blocking=true`면
:class:`FieldCompletenessDegradedError`로 수집 transaction을 되돌려 실패로 남긴다.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.time_utils import serialize_utc
from app.models import CollectionRun

logger = logging.getLogger(__name__)

#: 기준선이 이 이상이면 "채워지던 필드"로 본다(``collapsed`` 규칙의 전제).
POPULATED_RATIO = 0.5
#: 이 이하는 "거의 0"이다(``collapsed`` 규칙). 수백 행 배치에서 1~2행만 남은 경우도 붕괴로 본다.
COLLAPSED_RATIO = 0.01
#: 직전 성공 실행을 찾을 때 볼 실행 상태. 휴게소 유가는 원천 저장 뒤 통계 발행만 실패하면 `partial_success`다.
BASELINE_RUN_STATUSES = ("success", "partial_success")
#: 운영 로그·Dagster 이벤트에서 찾는 고정 event 이름.
DEGRADED_EVENT = "transport_field_completeness_degraded"
#: Dagster 결과 metadata·관리 화면이 쓰는 고정 오류 코드.
DEGRADED_ERROR_CODE = "FIELD_COMPLETENESS_DEGRADED"


@dataclass(frozen=True)
class CompletenessSpec:
    """한 표에서 이번 배치 행을 고르는 방법과 채워져 있어야 할 필드.

    ``label``이 있으면 보고서 필드 이름이 ``"{label}.{field}"``가 된다(한 원천이 표 둘을 쓰는 휴게소 먹거리).
    """

    model: Any
    source: str
    fields: tuple[str, ...]
    label: str | None = None

    def key(self, name: str) -> str:
        return f"{self.label}.{name}" if self.label else name


@dataclass(frozen=True)
class FieldDegradation:
    field: str
    rule: str
    ratio: float
    baseline: float | None

    def as_json(self) -> dict[str, Any]:
        return {"field": self.field, "rule": self.rule, "ratio": self.ratio, "baseline": self.baseline}

    def describe(self) -> str:
        baseline = "-" if self.baseline is None else f"{self.baseline:.0%}"
        return f"{self.field} {self.rule} {self.ratio:.0%} (baseline {baseline})"


@dataclass(frozen=True)
class CompletenessReport:
    source: str
    #: 필드 이름 → (채워진 행, 배치 행).
    counts: dict[str, tuple[int, int]]
    degraded: tuple[FieldDegradation, ...]
    baseline: dict[str, float]
    baseline_run_id: int | None = None
    blocking: bool = False

    @property
    def status(self) -> str:
        return "degraded" if self.degraded else "ok"

    @property
    def ratios(self) -> dict[str, float]:
        return {name: _ratio(populated, total) for name, (populated, total) in self.counts.items() if total}

    def degraded_fields(self) -> list[str]:
        return [item.field for item in self.degraded]

    def summary(self) -> dict[str, Any]:
        """수집 결과(dict)·Dagster metadata에 싣는 작은 요약."""
        return {"field_completeness_status": self.status,
                "field_completeness_degraded": [f"{item.field}:{item.rule}" for item in self.degraded]}

    def as_json(self, *, checked_at: datetime) -> dict[str, Any]:
        return {
            "status": self.status,
            "checked_at": serialize_utc(checked_at).isoformat(),
            "fields": {name: {"populated": populated, "total": total, "ratio": _ratio(populated, total)}
                       for name, (populated, total) in self.counts.items()},
            "degraded": [item.as_json() for item in self.degraded],
            "baseline": self.baseline,
            "baseline_run_id": self.baseline_run_id,
        }


class FieldCompletenessDegradedError(RuntimeError):
    """차단 모드(`collection_field_completeness_blocking=true`)에서 채움률이 degraded인 배치. 문장에는 필드·비율만 있다."""


def _ratio(populated: int, total: int) -> float:
    return round(populated / total, 4) if total else 0.0


def evaluate(
    counts: dict[str, tuple[int, int]], previous_baseline: dict[str, float] | None, *, max_drop: float,
) -> tuple[tuple[FieldDegradation, ...], dict[str, float]]:
    """필드별 판정과 다음 실행이 쓸 기준선을 돌려준다(순수 함수, 테스트 정본).

    배치 행이 0인 필드는 판정하지 않고 기준선도 바꾸지 않는다(0건 배치는 각 수집기의 빈 집합 검사가 실패시킨다).
    """
    baseline = dict(previous_baseline or {})
    degraded: list[FieldDegradation] = []
    for name, (populated, total) in counts.items():
        if total <= 0:
            continue
        ratio = _ratio(populated, total)
        before = baseline.get(name)
        rule: str | None = None
        if populated == 0:
            rule = "all_null"
        elif before is not None and before >= POPULATED_RATIO and ratio <= COLLAPSED_RATIO:
            rule = "collapsed"
        elif before is not None and before - ratio > max_drop:
            rule = "dropped"
        if rule is None:
            baseline[name] = ratio
        else:
            degraded.append(FieldDegradation(field=name, rule=rule, ratio=ratio, baseline=before))
    return tuple(degraded), baseline


async def measure_batch(
    session: AsyncSession, specs: Sequence[CompletenessSpec], collected_at: datetime,
) -> dict[str, tuple[int, int]]:
    """이번 배치가 저장한 행(`last_seen_at == collected_at`)의 필드별 (non-null 행, 전체 행). 표마다 집계 한 번이다."""
    await session.flush()
    counts: dict[str, tuple[int, int]] = {}
    for spec in specs:
        columns = [func.count()] + [func.count(getattr(spec.model, name)) for name in spec.fields]
        row = (await session.execute(select(*columns).select_from(spec.model).where(
            spec.model.source == spec.source, spec.model.last_seen_at == collected_at,
        ))).one()
        total = int(row[0] or 0)
        for name, populated in zip(spec.fields, row[1:], strict=True):
            counts[spec.key(name)] = (int(populated or 0), total)
    return counts


async def _previous_report(session: AsyncSession, run: CollectionRun, source: str) -> tuple[int | None, dict[str, Any] | None]:
    """같은 trigger의 직전 성공 실행 중 이 원천의 보고서가 있는 가장 최근 것."""
    candidates = (await session.scalars(
        select(CollectionRun).where(
            CollectionRun.trigger == run.trigger,
            CollectionRun.id < run.id,
            CollectionRun.status.in_(BASELINE_RUN_STATUSES),
            CollectionRun.field_completeness.is_not(None),
        ).order_by(CollectionRun.id.desc()).limit(20)
    )).all()
    for candidate in candidates:
        report = (candidate.field_completeness or {}).get(source)
        if isinstance(report, dict):
            return candidate.id, report
    return None, None


async def record_field_completeness(
    session: AsyncSession,
    *,
    run_id: int,
    source: str,
    specs: Sequence[CompletenessSpec],
    collected_at: datetime,
    settings: Settings,
) -> CompletenessReport:
    """이번 배치를 재고 판정해 실행 행에 남긴다. 호출한 수집 transaction 안에서 쓴다(성공과 함께 commit).

    degraded면 고정 event 이름으로 경고 로그를 남긴다. 차단 모드면 기록 대신 :class:`FieldCompletenessDegradedError`를 던져
    수집기가 transaction을 되돌리고 실패로 남기게 한다.
    """
    run = await session.get(CollectionRun, run_id)
    if run is None:
        raise RuntimeError(f"collection run {run_id} disappeared before field completeness check")
    counts = await measure_batch(session, specs, collected_at)
    baseline_run_id, previous = await _previous_report(session, run, source)
    previous_baseline = previous.get("baseline") if previous else None
    degraded, baseline = evaluate(
        counts, previous_baseline if isinstance(previous_baseline, dict) else None,
        max_drop=settings.collection_field_completeness_max_drop,
    )
    report = CompletenessReport(source=source, counts=counts, degraded=degraded, baseline=baseline,
                                baseline_run_id=baseline_run_id,
                                blocking=settings.collection_field_completeness_blocking)
    if degraded:
        logger.warning("%s source=%s run_id=%s blocking=%s fields=%s", DEGRADED_EVENT, source, run_id,
                       report.blocking, "; ".join(item.describe() for item in degraded))
        if report.blocking:
            raise FieldCompletenessDegradedError(
                f"{source}: field completeness degraded: " + "; ".join(item.describe() for item in degraded))
    # JSON 열은 제자리 변경을 추적하지 않으므로 새 dict로 바꿔 넣는다.
    run.field_completeness = {**(run.field_completeness or {}), source: report.as_json(checked_at=collected_at)}
    return report


def latest_report(run: CollectionRun | None, source: str) -> dict[str, Any] | None:
    """운영 상태 화면용: 실행 행에 남은 이 원천의 보고서."""
    if run is None or not isinstance(run.field_completeness, dict):
        return None
    report = run.field_completeness.get(source)
    return report if isinstance(report, dict) else None
