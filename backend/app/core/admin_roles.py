"""관리 화면 역할(viewer·operator·admin)과 관리자 경로별 최소 역할.

소유자 결정(2026-12-17): 공용 모델은 kor-travel-common에서 정의 중이다(미배포 — 배포 뒤 import만 바꾼다).

- 역할은 셋이고 위계는 `admin ⊇ operator ⊇ viewer`다. viewer = 조회, operator = 수집 실행·운영 조작,
  admin = 설정·키·파괴적 작업.
- 관리 BFF가 세션 역할(env `TRANSPORT_UI_SESSION_ROLES`, 기본 `admin`)을 `x-transport-admin-roles`(쉼표 구분)로 싣는다.
  관리자 토큰이 맞은 요청에서만 이 헤더를 믿는다(토큰 판정이 먼저다 — 실패면 지금처럼 404).
- 헤더가 있는데 모르는 역할이 섞였거나 비었으면 언제나 403이다. 헤더가 없으면 `TRANSPORT_ADMIN_ROLES_REQUIRED=true`
  (운영 overlay)에서 403, 아니면 예전 단일 관리자처럼 `admin`으로 본다(개발·시험·이전 BFF 호환).
- 경로별 최소 역할은 `required_role`이 정한다. 모르는 쓰기는 admin이다(fail-closed).
"""

from __future__ import annotations

import re
from typing import Literal

Role = Literal["viewer", "operator", "admin"]

ROLES: tuple[Role, ...] = ("viewer", "operator", "admin")
_LEVEL = {role: index for index, role in enumerate(ROLES)}
ROLES_HEADER = "x-transport-admin-roles"
#: 헤더가 없고 강제하지 않는 환경의 역할(예전 단일 관리자).
LEGACY_ROLES: frozenset[str] = frozenset({"admin"})
_MAX_HEADER_CHARS = 200

#: 관리 BFF 시스템 호출(로그인 전 기록)이라 세션 역할이 없다 — 토큰만 본다.
_TOKEN_ONLY = {("POST", "/v1/admin/auth-events")}
#: 읽기지만 admin만: 백업 파일 내려받기(DB 전체 — 런타임 설정의 provider 키 포함).
_ADMIN_READS = (re.compile(r"^/v1/admin/backups/[^/]+$"),)
#: 쓰기별 최소 역할. 위에서부터 첫 일치. 없으면 admin.
_WRITES: tuple[tuple[str, re.Pattern[str], Role], ...] = (
    ("PATCH", re.compile(r"^/v1/admin/settings$"), "admin"),
    ("POST", re.compile(r"^/v1/admin/backups/restore$"), "admin"),
    ("POST", re.compile(r"^/v1/admin/backups$"), "operator"),
    ("POST", re.compile(r"^/v1/admin/collect$"), "operator"),
    # 좌표 보정·역 매핑 수동/자동 적용(운영 데이터 보정).
    ("POST", re.compile(r"^/v1/transport/admin/.+$"), "operator"),
    # 운영 콘솔 동작. 동작별 세부(강제 종료는 admin)는 `OPS_ACTION_ROLES`가 정한다.
    ("POST", re.compile(r"^/v1/ops/actions(/[^/]+/recover)?$"), "operator"),
)
#: 운영 콘솔 동작별 최소 역할. 표에 없는 동작은 admin이다.
OPS_ACTION_ROLES: dict[str, Role] = {
    "job.launch": "operator", "run.cancel": "operator", "run.reexecute": "operator",
    "schedule.start": "operator", "schedule.stop": "operator", "sensor.start": "operator", "sensor.stop": "operator",
    "failure.ack": "operator", "failure.mute": "operator", "failure.unmute": "operator",
    "run.force_terminate": "admin",
}


def normalize_path(path: str) -> str:
    return "/" + path.strip("/").lower() if path.strip("/") else "/"


def required_role(method: str, path: str) -> Role | None:
    """관리자 경로의 최소 역할. None이면 역할을 보지 않는다(토큰만)."""
    method = method.upper()
    path = normalize_path(path)
    if (method, path) in _TOKEN_ONLY:
        return None
    if method in {"GET", "HEAD", "OPTIONS"}:
        return "admin" if any(pattern.match(path) for pattern in _ADMIN_READS) else "viewer"
    for write_method, pattern, role in _WRITES:
        if method == write_method and pattern.match(path):
            return role
    return "admin"


def parse_roles(raw: str | None, *, required: bool) -> frozenset[str] | None:
    """헤더 → 역할 집합. 형식이 틀렸거나(강제 환경에서) 없으면 None(= 403)."""
    if raw is None:
        return None if required else LEGACY_ROLES
    if len(raw) > _MAX_HEADER_CHARS:
        return None
    parts = {part.strip().lower() for part in raw.split(",")}
    parts.discard("")
    if not parts or not parts <= set(ROLES):
        return None
    return frozenset(parts)


def has_role(roles: frozenset[str], required: Role) -> bool:
    return max((_LEVEL[role] for role in roles if role in _LEVEL), default=-1) >= _LEVEL[required]


def ordered(roles: frozenset[str]) -> list[str]:
    return [role for role in ROLES if role in roles]
