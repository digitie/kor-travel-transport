"""Dagster run 하나가 띄우는 Python 프로세스와 run 수를 줄이는 프로젝트 무관 도구.

kortravelcommon(`kortravelcommon.dagster_runtime`) 이관 후보다. 이 모듈은 Dagster와 표준 라이브러리만 쓰고 transport의
설정·서비스·태그 이름을 모른다 — 프로젝트 배선은 호출자(`app.dagster.definitions`)가 넘긴다.

배경(2026-12-11 odroid 실측, docs/reports/2026-12-11-dagster-run-overhead.md): 공용 instance는 `DefaultRunLauncher`라 run마다
code-server가 run worker 프로세스를 새로 띄워 code location 전체를 다시 import한다. 여기에 `multiprocess_executor`는 **step마다**
자식 프로세스를 하나 더 띄워 같은 import를 반복한다. A55×4 호스트가 부하 평균 50~70일 때 프로세스 하나의 기동만 수십 초였다.

- `SINGLE_PROCESS_EXECUTOR`: step을 run worker 안에서 차례로 실행한다. run 하나 = 프로세스 하나.
- `consolidated_job`: 같은 주기의 독립 수집 여러 개를 run 하나에 담는다. 사슬(chain)끼리는 입력을 주고받지 않으므로 한 사슬의
  실패는 그 사슬의 뒤 op만 건너뛰게 하고 다른 사슬은 그대로 실행된다(Dagster 실행 계획의 기본 의미). 실행 순서는 선언 순서다.
- `escalate_run_tag`: 여러 op가 한 run의 요약 태그를 나눠 쓸 때 더 나쁜 값으로만 올린다(나중 op가 앞 op의 경고를 덮지 않게).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from dagster import JobDefinition, OpDefinition, in_process_executor, job

#: step을 run worker 프로세스 안에서 차례로 실행한다. `multiprocess_executor.configured({"max_concurrent": 1})`와 실행 순서·
#: 직렬성은 같고, step마다 자식 프로세스(=code location 재import)를 띄우지 않는다. op `RetryPolicy`·run 종료 요청(interrupt)도
#: 같은 프로세스에서 처리된다.
SINGLE_PROCESS_EXECUTOR = in_process_executor

#: 실행 계획이 같은 차례에 실행할 수 있는 step을 고르는 우선순위 op 태그(클수록 먼저). run 큐의 `dagster/priority`(job 태그)와
#: 이름은 같지만 op 호출 태그라 run 순서에는 영향이 없다.
STEP_PRIORITY_TAG = "dagster/priority"


def single_process_job(**job_kwargs: Any) -> Callable[[Callable[..., Any]], JobDefinition]:
    """`@job`과 같되 executor를 `SINGLE_PROCESS_EXECUTOR`로 고정한다."""
    if "executor_def" in job_kwargs:
        raise TypeError("single_process_job은 executor를 고정한다(executor_def를 넘기지 않는다).")
    return job(executor_def=SINGLE_PROCESS_EXECUTOR, **job_kwargs)


def consolidated_job(
    *, name: str, chains: Sequence[Sequence[OpDefinition]], tags: Mapping[str, str] | None = None,
    description: str | None = None,
) -> JobDefinition:
    """독립 사슬 여러 개를 run 하나·프로세스 하나로 실행하는 job.

    `chains`의 각 항목은 op의 사슬이다. 사슬의 첫 op는 입력이 없고, 다음 op는 앞 op의 출력을 첫 입력으로 받는다
    (`prepare(collect())`). 사슬끼리는 의존하지 않는다 — 한 사슬의 op가 실패하면 그 사슬의 뒤 op만 건너뛰고, 다른 사슬은
    실행된다. run 상태는 실패한 op가 하나라도 있으면 FAILURE다(원천별 결과는 op 결과 metadata·실패 event로 본다).

    실행 순서(한 프로세스라 직렬): 모든 사슬의 **첫 op**를 선언 순서대로 먼저, 그다음 꼬리 op들을 선언 순서대로. 꼬리(파생 본문
    준비처럼 수집 뒤의 부가 작업)가 다음 사슬의 수집을 늦추지 않게 한다.

    같은 op가 여러 사슬에 나오면 둘째부터 `<op 이름>_<사슬 번호>`로 별칭을 붙인다(step key 충돌 방지).
    """
    normalized = [tuple(chain) for chain in chains]
    if not normalized or any(not chain for chain in normalized):
        raise ValueError("consolidated_job에는 비어 있지 않은 사슬이 하나 이상 필요합니다.")
    for chain in normalized:
        for node in chain:
            if not isinstance(node, OpDefinition):
                raise TypeError(f"사슬의 항목은 op여야 합니다: {node!r}")
    head_count = len(normalized)
    tail_count = sum(len(chain) - 1 for chain in normalized)

    def body() -> None:
        seen: set[str] = set()
        tail_rank = 0
        for index, chain in enumerate(normalized):
            output = None
            for position, node in enumerate(chain):
                invocation = node.alias(f"{node.name}_{index}") if node.name in seen else node
                seen.add(node.name)
                if position == 0:
                    # 첫 op들: 선언 순서대로 꼬리보다 먼저.
                    priority = tail_count + head_count - index
                    output = invocation.tag({STEP_PRIORITY_TAG: str(priority)})()
                else:
                    tail_rank += 1
                    output = invocation.tag({STEP_PRIORITY_TAG: str(tail_count - tail_rank)})(output)

    body.__name__ = name
    return job(name=name, tags=dict(tags or {}), description=description, executor_def=SINGLE_PROCESS_EXECUTOR)(body)


def escalate_run_tag(
    context: Any, key: str, value: str, ranks: Mapping[str, int], *, deferred_warning: str | None = None,
) -> bool:
    """자기 run의 요약 태그 `key`를 `ranks`상 더 나쁜(큰) 값으로만 올린다. 부가 기록 장애로 op를 실패시키지 않는다.

    `ranks`에 없는 값이나 이미 같거나 더 나쁜 값이 있으면 아무것도 하지 않는다. 바꿨으면 True. 한 run의 op는
    `SINGLE_PROCESS_EXECUTOR`에서 차례로 돌므로 읽고-쓰기 사이에 다른 op가 끼지 않는다. 기록이 실패하면 `deferred_warning`
    (기본 `RUN_TAG_DEFERRED key=<key>`) 한 줄을 op 로그에 남긴다.
    """
    if value not in ranks:
        return False
    try:
        instance = getattr(context, "instance", None)
        run_id = getattr(context, "run_id", None)
        if instance is None or not run_id:
            return False
        run = instance.get_run_by_id(run_id)
        if run is None:
            return False
        previous = (getattr(run, "tags", None) or {}).get(key)
        if previous in ranks and ranks[previous] >= ranks[value]:
            return False
        instance.add_run_tags(run_id, {key: value})
        return True
    except Exception:  # noqa: BLE001 — 요약 태그는 관측 보조다.
        with contextlib.suppress(Exception):
            context.log.warning(deferred_warning or f"RUN_TAG_DEFERRED key={key}")
        return False
