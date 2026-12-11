"""Dagster run 하나가 띄우는 Python 프로세스와 run 수를 줄이는 프로젝트 무관 도구.

kortravelcommon(`kortravelcommon.dagster_runtime`) 이관 후보다. 이 모듈은 Dagster와 표준 라이브러리만 쓰고 transport의
설정·서비스·태그 이름을 모른다 — 프로젝트 배선은 호출자(`app.dagster.definitions`)가 넘긴다.

배경(2026-12-11 odroid 실측, docs/reports/2026-12-11-dagster-run-overhead.md): 공용 instance는 `DefaultRunLauncher`라 run마다
code-server가 run worker 프로세스를 새로 띄워 code location 전체를 다시 import한다. 여기에 `multiprocess_executor`는 **step마다**
자식 프로세스를 하나 더 띄워 같은 import를 반복한다. A55×4 호스트가 부하 평균 50~70일 때 프로세스 하나의 기동만 수십 초였다.

- `SINGLE_PROCESS_EXECUTOR`: step을 run worker 안에서 차례로 실행한다. run 하나 = 프로세스 하나.
- `RETRY_WAIT_EXECUTOR`: op `RetryPolicy`의 대기(`delay`)가 있는 job용. in-process executor는 재시도 대기를 run worker 안의
  `time.sleep`으로 하므로 그동안 run 종료 요청·`dagster/max_runtime`·배포 창 대기가 최대 그 지연만큼 늦는다(2026-12-11 적대 리뷰
  재현: 종료까지 40초 vs 8초). multiprocess executor는 대기 중에도 종료를 본다. 이런 job은 드물게 돌므로 step 프로세스 비용이 작다.
- `executor_for(*ops)`: 위 둘 중 하나를 고른다(재시도 대기가 있는 op가 하나라도 있으면 `RETRY_WAIT_EXECUTOR`).
- `consolidated_job`: 같은 주기의 독립 수집 여러 개를 run 하나에 담는다. 사슬(chain)끼리는 입력을 주고받지 않으므로 한 사슬의
  op가 **예외로 실패**하면 그 사슬의 뒤 op만 건너뛰고 다른 사슬은 그대로 실행된다(Dagster 실행 계획의 기본 의미). 한 프로세스에서
  직렬이므로 **느림과 프로세스 장애는 격리하지 않는다** — 한 사슬이 느리면 뒤 사슬과 다음 tick이 밀리고, run worker가 죽으면 모든
  사슬이 그 run을 잃는다. 실행 순서는 선언 순서다.
- `escalate_run_tag`: 여러 op가 한 run의 요약 태그를 나눠 쓸 때 더 나쁜 값으로만 올린다(나중 op가 앞 op의 경고를 덮지 않게).
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from dagster import ExecutorDefinition, JobDefinition, OpDefinition, in_process_executor, job, multiprocess_executor

#: step을 run worker 프로세스 안에서 차례로 실행한다. `multiprocess_executor.configured({"max_concurrent": 1})`와 실행 순서·
#: 직렬성은 같고, step마다 자식 프로세스(=code location 재import)를 띄우지 않는다. run 종료 요청은 op 안에서
#: `DagsterExecutionInterruptedError`로 받는다. 단 op `RetryPolicy`의 대기는 막힌 sleep이다 — 그런 job은 `RETRY_WAIT_EXECUTOR`.
SINGLE_PROCESS_EXECUTOR = in_process_executor
#: 재시도 대기가 있는 job의 executor. step마다 자식 프로세스를 띄우지만 재시도 대기 중에도 종료 요청을 바로 처리한다.
RETRY_WAIT_EXECUTOR = multiprocess_executor.configured({"max_concurrent": 1}, name="retry_wait_multiprocess")

#: 실행 계획이 같은 차례에 실행할 수 있는 step을 고르는 우선순위 op 태그(클수록 먼저). run 큐의 `dagster/priority`(job 태그)와
#: 이름은 같지만 op 호출 태그라 run 순서에는 영향이 없다.
STEP_PRIORITY_TAG = "dagster/priority"
#: consolidated_job이 정하는 인자 — `job_kwargs`로 덮지 않는다.
_RESERVED_JOB_KWARGS = frozenset({"name", "tags", "description", "executor_def"})


def _waits_before_retry(node: OpDefinition) -> bool:
    policy = node.retry_policy
    return policy is not None and policy.max_retries > 0 and bool(policy.delay)


def executor_for(*ops: OpDefinition) -> ExecutorDefinition:
    """op들에 맞는 executor. 재시도 대기가 있는 op가 하나라도 있으면 `RETRY_WAIT_EXECUTOR`, 아니면 `SINGLE_PROCESS_EXECUTOR`."""
    return RETRY_WAIT_EXECUTOR if any(_waits_before_retry(node) for node in ops) else SINGLE_PROCESS_EXECUTOR


def single_process_job(**job_kwargs: Any) -> Callable[[Callable[..., Any]], JobDefinition]:
    """`@job`과 같되 executor를 `SINGLE_PROCESS_EXECUTOR`로 고정한다(재시도 대기가 있는 op는 넣지 않는다)."""
    if "executor_def" in job_kwargs:
        raise TypeError("single_process_job은 executor를 고정한다(executor_def를 넘기지 않는다).")
    return job(executor_def=SINGLE_PROCESS_EXECUTOR, **job_kwargs)


def consolidated_job(
    *, name: str, chains: Sequence[Sequence[OpDefinition]], tags: Mapping[str, str] | None = None,
    description: str | None = None, **job_kwargs: Any,
) -> JobDefinition:
    """독립 사슬 여러 개를 run 하나로 실행하는 job.

    `chains`의 각 항목은 op의 사슬이다. 사슬의 첫 op는 입력이 없고, 다음 op는 앞 op의 출력을 첫 입력으로 받는다
    (`prepare(collect())`). 사슬끼리는 의존하지 않는다 — 한 사슬의 op가 예외로 실패하면 그 사슬의 뒤 op만 건너뛰고, 다른 사슬은
    실행된다. run 상태는 실패한 op가 하나라도 있으면 FAILURE다(원천별 결과는 op 결과 metadata·실패 event로 본다). 느림·프로세스
    장애는 격리하지 않는다(모듈 설명).

    실행 순서(직렬): 모든 사슬의 **첫 op**를 선언 순서대로 먼저, 그다음 꼬리 op들을 선언 순서대로(op 호출 태그
    `STEP_PRIORITY_TAG`로 고정한다 — 이름 순서와 무관). 꼬리(파생 본문 준비처럼 수집 뒤의 부가 작업)가 다음 사슬의 수집을 늦추지 않게 한다.

    같은 op가 여러 번 나오면 둘째부터 `<op 이름>_<n>` 별칭을 붙인다(다른 op 이름·앞 별칭과 겹치지 않는 가장 작은 n).
    executor는 `executor_for`가 고른다. 나머지 `@job` 인자(`resource_defs`, `config`, `hooks`, `op_retry_policy` 등)는
    `job_kwargs`로 넘긴다.
    """
    reserved = _RESERVED_JOB_KWARGS & set(job_kwargs)
    if reserved:
        raise TypeError(f"consolidated_job이 정하는 인자는 넘기지 않는다: {sorted(reserved)}")
    normalized = [tuple(chain) for chain in chains]
    if not normalized or any(not chain for chain in normalized):
        raise ValueError("consolidated_job에는 비어 있지 않은 사슬이 하나 이상 필요합니다.")
    for chain in normalized:
        for node in chain:
            if not isinstance(node, OpDefinition):
                raise TypeError(f"사슬의 항목은 op여야 합니다: {node!r}")
    head_count = len(normalized)
    tail_count = sum(len(chain) - 1 for chain in normalized)

    # 별칭은 정의 시점에 한 번 정한다(사슬 순서대로 결정적이다).
    taken = {node.name for chain in normalized for node in chain}
    seen: set[str] = set()
    names: list[list[str]] = []
    for chain in normalized:
        chain_names = []
        for node in chain:
            if node.name not in seen:
                seen.add(node.name)
                chain_names.append(node.name)
                continue
            suffix = 1
            while f"{node.name}_{suffix}" in taken:
                suffix += 1
            alias = f"{node.name}_{suffix}"
            taken.add(alias)
            chain_names.append(alias)
        names.append(chain_names)

    def body() -> None:
        tail_rank = 0
        for index, chain in enumerate(normalized):
            output = None
            for position, node in enumerate(chain):
                alias = names[index][position]
                invocation = node.alias(alias) if alias != node.name else node
                if position == 0:
                    priority = tail_count + head_count - index
                    output = invocation.tag({STEP_PRIORITY_TAG: str(priority)})()
                else:
                    tail_rank += 1
                    output = invocation.tag({STEP_PRIORITY_TAG: str(tail_count - tail_rank)})(output)

    body.__name__ = name
    executor = executor_for(*(node for chain in normalized for node in chain))
    return job(name=name, tags=dict(tags or {}), description=description, executor_def=executor, **job_kwargs)(body)


def escalate_run_tag(
    context: Any, key: str, value: str, ranks: Mapping[str, int], *, deferred_warning: str | None = None,
) -> bool:
    """자기 run의 요약 태그 `key`를 `ranks`상 더 나쁜(큰) 값으로만 올린다. 부가 기록 장애로 op를 실패시키지 않는다.

    `ranks`에 없는 값이나 이미 같거나 더 나쁜 값이 있으면 아무것도 하지 않는다. 바꿨으면 True. 한 run의 op는
    직렬 executor에서 차례로 돌므로 읽고-쓰기 사이에 다른 op가 끼지 않는다. 기록이 실패하면 `deferred_warning`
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
