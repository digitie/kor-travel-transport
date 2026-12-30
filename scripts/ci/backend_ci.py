#!/usr/bin/env python3
"""backend CI 보조 도구 — 변경 경로 판정, pytest shard 계획, shard 합집합 검증.

표준 라이브러리만 쓴다(`changes`·`verify`는 uv 환경 없이 runner의 python3로 돈다).

- `changes`: PR이 backend 결과에 영향을 줄 수 있는 경로를 하나라도 바꿨는지 판정한다.
  판정은 보수적이다. 아래 SKIP 영역(프런트엔드·문서·agent 문서) 밖의 경로는 모두 backend 영향으로 보고,
  SKIP 영역 안이어도 backend 시험이 읽는 파일(KEEP)은 영향으로 본다.
- `run`: `pytest --collect-only -q` 결과를 파일 단위로 묶어 저장된 파일별 소요 시간으로 (runner 수 × WORKERS)개 조각에
  결정적으로 나누고(LPT), 이 runner가 맡은 조각을 pytest 프로세스 여러 개로 함께 돌린다. 프로세스마다 데이터베이스와
  임시 폴더가 따로다(시험이 표를 비우므로 데이터베이스 하나를 나눠 쓸 수 없다). 하나라도 실패하면 실패한다.
- `verify`: 각 shard가 실제 실행한 node id의 합집합이 전체 수집 목록과 정확히 같은지(누락·중복 없음),
  shard가 읽은 저장소 파일이 모두 `changes`에서 backend 영향으로 판정되는지 검사한다.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import shlex
import subprocess
import sys
import threading
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_common"))
from ci_changed_paths import changed_or_none

# backend 시험·검사와 무관한 영역. 이 영역 밖은 모두 backend 영향이다.
SKIP_PREFIXES = (
    "docs/",
    "frontend/",
    "packages/kor-travel-transport-admin/frontend/",
    ".claude/",
    ".codex/",
    ".agents/",
)
# SKIP 영역 안이어도 backend 시험·검사가 읽는 파일. 실제 읽기는 `verify`가 shard 기록으로 다시 확인한다.
KEEP_EXACT = frozenset({
    "docs/openapi.json",  # export_openapi.py --check, test_lifespan
    "docs/current-state.md",  # test_docs_current_paths
    "docs/runbooks/deployment.md",  # test_docs_current_paths
    "docs/runbooks/transport-retry-split.patch",  # test_retry_rollback
    "docs/architecture/shared-db-dagster.md",  # test_deploy_prod_remote_guard
})
KEEP_PREFIXES = (
    "frontend/src/app/api/",  # test_service_exports가 공개 앱 backend proxy route를 읽는다.
)
# 이미지·배포 계약 시험이 읽거나 glob하는 파일 이름.
KEEP_NAME_PATTERNS = ("Dockerfile*", "*.dockerignore", ".env*")
# 관리 UI는 backend 시험이 TS/JS 원본 전체를 훑는다(test_transport_admin_contract·test_transport_production_ports 등).
ADMIN_FRONTEND = "packages/kor-travel-transport-admin/frontend/"
ADMIN_SKIP_SUFFIXES = frozenset({
    ".css", ".scss", ".md", ".mdx", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".woff", ".woff2",
})

# 관리 화면의 격리 E2E가 보는 경로. 공개 주차장 앱은 관리 화면이 함께 묶고 parking-admin이 따로 띄운다.
E2E_PREFIXES = (ADMIN_FRONTEND, "frontend/", "backend/alembic/versions/")
E2E_PATTERNS = (
    "scripts/start-standalone-web.mjs",
    "backend/app/core/ops*.py",
    ".github/workflows/transport-admin-isolated-e2e.yml",
)


def is_e2e_affecting(path: str) -> bool:
    return path.startswith(E2E_PREFIXES) or any(fnmatch.fnmatchcase(path, pattern) for pattern in E2E_PATTERNS)


def is_backend_affecting(path: str) -> bool:
    """저장소 루트 기준 POSIX 경로가 backend 시험 결과에 영향을 줄 수 있으면 True."""
    if path in KEEP_EXACT or path.startswith(KEEP_PREFIXES):
        return True
    name = PurePosixPath(path).name
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in KEEP_NAME_PATTERNS):
        return True
    if path.startswith(ADMIN_FRONTEND):
        return PurePosixPath(path).suffix.lower() not in ADMIN_SKIP_SUFFIXES
    if path.startswith(SKIP_PREFIXES):
        return False
    # 루트의 사람용 Markdown(AGENTS.md, README.md 등)만 건너뛴다. 하위 경로의 .md는 영향으로 본다.
    if "/" not in path and path.endswith(".md"):
        return False
    return True


def _write_output(name: str, value: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as handle:
            handle.write(f"{name}={value}\n")
    print(f"{name}={value}")


def cmd_changes(args: argparse.Namespace) -> int:
    paths = changed_or_none(args.base, head=args.head)
    if paths is None:
        _write_output("backend", "true")
        _write_output("e2e", "true")
        return 0
    paths.sort()
    affecting = [p for p in paths if is_backend_affecting(p)]
    print(f"변경 파일 {len(paths)}개, backend 영향 {len(affecting)}개")
    for path in affecting[:50]:
        print(f"  backend 영향: {path!r}")
    if len(affecting) > 50:
        print(f"  … 외 {len(affecting) - 50}개")
    # 빈 diff는 판정 근거가 없으므로 실행한다.
    _write_output("backend", "true" if affecting or not paths else "false")
    _write_output("e2e", "true" if not paths or any(map(is_e2e_affecting, paths)) else "false")
    return 0


def read_collected(path: Path) -> list[str]:
    import shard_tests

    try:
        return shard_tests.read_collected(path)
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from None


def build_plan(ids: list[str], durations: dict[str, float], shards: int) -> list[list[str]]:
    import shard_tests

    try:
        plan = shard_tests.build_plan(ids, durations, shards, default_seconds_per_test=0.7)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    # 기존 실행 순서는 수집 순서가 아니라 조각 안의 경로순이다.
    return [sorted(files) for files in plan]


def worker_shards(shard: int, shards: int, workers: int) -> list[int]:
    """runner `shard`가 맡는 조각 번호(1부터). 모든 runner의 몫을 합치면 1..shards*workers가 한 번씩 나온다."""
    return [shard + shards * index for index in range(workers)]


def worker_database_url(url: str, worker: int) -> str:
    """데이터베이스 이름 뒤에 `_w<번호>`를 붙인다. workflow가 같은 이름으로 미리 만들어 둔다."""
    base, separator, query = url.partition("?")
    if base.count("/") < 3 or base.endswith("/"):
        raise SystemExit("데이터베이스 이름이 있는 URL이 필요하다")
    return f"{base}_w{worker}{separator}{query}"


def _relay(prefix: str, stream) -> None:
    for line in stream:
        print(f"{prefix} {line}", end="" if line.endswith("\n") else "\n", flush=True)


def cmd_run(args: argparse.Namespace) -> int:
    records = Path(args.records)
    url = os.environ["TEST_DATABASE_URL"]
    ids = read_collected(Path(args.collected))
    durations = json.loads(Path(args.durations).read_text(encoding="utf-8"))
    plan = build_plan(ids, durations, args.shards * args.workers)
    pieces = [plan[piece - 1] for piece in worker_shards(args.shard, args.shards, args.workers)]
    # 옛 기록과 섞이면 verify가 틀린 결과를 낸다. pytest를 하나라도 띄우기 전에 멈춘다.
    if used := [str(path) for path in sorted(records.glob("worker-*"))]:
        raise SystemExit(f"--records 폴더에 전에 돌린 기록이 있다. 지우거나 새 폴더를 쓴다: {used}")
    processes = []
    for worker, files in enumerate(pieces, start=1):
        print(f"worker {worker}: 파일 {len(files)}개, 저장 소요 합 {sum(durations.get(f, 0.0) for f in files):.0f}s")
        record = (records / f"worker-{worker}").resolve()
        record.mkdir(parents=True)
        (record / "files.txt").write_text("\n".join(files) + "\n", encoding="utf-8")
        (record / "collected.txt").write_text(Path(args.collected).read_text(encoding="utf-8"), encoding="utf-8")
        database = worker_database_url(url, worker)
        environment = {**os.environ, "BACKEND_CI_RECORD_DIR": str(record), "DATABASE_URL": database,
                       "TEST_DATABASE_URL": database, "PYTHONUNBUFFERED": "1"}
        # 임시 폴더를 나눈다. 기본 위치는 세 번 전 것을 지우므로 함께 도는 프로세스가 서로 지울 수 있다.
        # 한 시험이 5분 넘게 멈추면 모든 스레드의 위치를 로그에 남긴다. 끝내지는 않는다(job의 timeout-minutes가 끝낸다).
        command = ["pytest", "-q", "-rs", "--durations=25", "-o", "faulthandler_timeout=300", "-p", "pytest_ci_record",
                   f"--basetemp={record.parent.parent / f'pytest-worker-{worker}'}", *files]
        process = subprocess.Popen(command, env=environment, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding="utf-8", errors="replace")
        relay = threading.Thread(target=_relay, args=(f"[{worker}]", process.stdout), daemon=True)
        relay.start()
        processes.append((worker, process, relay))
    failed = []
    for worker, process, relay in processes:
        code = process.wait()
        # 시험이 남긴 자식 프로세스가 출력을 쥐고 있으면 끝나지 않는다. 결과는 이미 나왔으므로 더 기다리지 않는다.
        relay.join(timeout=30)
        if relay.is_alive():
            print(f"::warning::worker {worker}: 끝난 뒤에도 출력을 쥔 프로세스가 있어 로그 끝이 빠질 수 있다", flush=True)
        print(f"worker {worker}: pytest 종료 코드 {code}", flush=True)
        if code != 0:
            failed.append(worker)
    if failed:
        print(f"::error::pytest가 실패한 worker: {failed} — 로그에서 줄 앞의 번호로 찾는다")
        print("같은 순서로 다시 돌리기(backend 폴더, 비어 있는 시험용 PostgreSQL에 migration을 한 뒤). "
              f"files.txt는 artifact backend-shard-{args.shard}에도 있다:")
        for worker in failed:
            path = (records / f"worker-{worker}" / "files.txt").resolve()
            print(f"  worker {worker}: uv run pytest -q $(cat {shlex.quote(str(path))})")
    return 1 if failed else 0


def cmd_verify(args: argparse.Namespace) -> int:
    root = Path(args.records)
    # artifact마다 worker 폴더가 있다. record.json이 없는 worker(중간에 죽음)도 폴더로 세어 아래에서 실패시킨다.
    shard_dirs = sorted(p.parent for p in root.rglob("collected.txt"))
    dead = [p.relative_to(root).as_posix() for p in shard_dirs if not (p / "record.json").is_file()]
    if dead:
        raise SystemExit(f"실행 기록을 남기지 못한 조각: {dead}")
    if len(shard_dirs) != args.shards:
        raise SystemExit(f"shard 기록 {len(shard_dirs)}개 — {args.shards}개가 필요하다: "
                         f"{[p.relative_to(root).as_posix() for p in shard_dirs]}")
    failures: list[str] = []
    collected_sets = {tuple(read_collected(d / "collected.txt")) for d in shard_dirs}
    if len(collected_sets) != 1:
        failures.append("shard마다 전체 수집 목록이 다르다(계획이 결정적이지 않다)")
    expected = list(next(iter(collected_sets)))
    executed: Counter[str] = Counter()
    durations: dict[str, float] = defaultdict(float)
    accessed: set[str] = set()
    for shard_dir in shard_dirs:
        record = json.loads((shard_dir / "record.json").read_text(encoding="utf-8"))
        executed.update(record["executed"])
        for file, seconds in record["file_durations"].items():
            durations[file] += seconds
        accessed.update(record["accessed"])
        print(f"{shard_dir.relative_to(root).as_posix()}: 시험 {len(record['executed'])}개, 소요 합 {sum(record['file_durations'].values()):.0f}s, "
              f"pytest 세션 {record['session_seconds']:.0f}s, 단계 {record.get('phase_seconds', {})}")
    missing = sorted(set(expected) - set(executed))
    extra = sorted(set(executed) - set(expected))
    duplicated = sorted(node for node, count in executed.items() if count > 1)
    if missing:
        failures.append(f"어느 shard도 실행하지 않은 시험 {len(missing)}개: {missing[:10]}")
    if extra:
        failures.append(f"전체 수집에 없는 시험 {len(extra)}개: {extra[:10]}")
    if duplicated:
        failures.append(f"두 shard 이상에서 실행된 시험 {len(duplicated)}개: {duplicated[:10]}")
    unclassified = sorted(path for path in accessed if not is_backend_affecting(path))
    if unclassified:
        failures.append(
            "backend 시험이 읽었지만 경로 판정이 backend 무관으로 보는 파일 — "
            f"scripts/ci/backend_ci.py KEEP 목록에 추가한다: {unclassified}"
        )
    print(f"전체 수집 {len(expected)}개, 실행 {sum(executed.values())}개, backend 밖 읽은 파일 {len(accessed)}개")
    if args.durations_out:
        Path(args.durations_out).write_text(
            json.dumps({f: round(s, 2) for f, s in sorted(durations.items())}, ensure_ascii=False, indent=1) + "\n",
            encoding="utf-8",
        )
    for failure in failures:
        print(f"::error::{failure}")
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    changes = sub.add_parser("changes")
    changes.add_argument("--base", required=True)
    changes.add_argument("--head", required=True)
    changes.set_defaults(func=cmd_changes)
    run = sub.add_parser("run")
    run.add_argument("--collected", required=True)
    run.add_argument("--durations", required=True)
    run.add_argument("--shards", type=int, required=True, help="runner 수")
    run.add_argument("--shard", type=int, required=True)
    run.add_argument("--workers", type=int, required=True, help="runner 하나에서 함께 도는 pytest 수")
    run.add_argument("--records", required=True)
    run.set_defaults(func=cmd_run)
    verify = sub.add_parser("verify")
    verify.add_argument("--records", required=True)
    verify.add_argument("--shards", type=int, required=True)
    verify.add_argument("--durations-out")
    verify.set_defaults(func=cmd_verify)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
