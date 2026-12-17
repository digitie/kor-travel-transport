"""관리 화면 역할(viewer·operator·admin)과 관리자 경로별 최소 역할.

소유자 결정(2026-12-17), common ADR-024·`docs/standards/admin-console.md` AC-10~15.

위쪽 절반은 `kortravelcommon.admin_roles`(Python 1.7.0, 미배포) 공개 API의 **같은 이름 사본**이다. 1.7.0 배포 뒤
`from kortravelcommon.admin_roles import ...`로 바꾸고 이 사본을 지운다(동작을 바꾸지 않는다). 아래쪽은 Transport 고유의
경로·동작별 최소 역할이다(라우트 등급은 앱이 주입한다 — AC-12).

- 세션 역할: 관리 BFF env `TRANSPORT_ADMIN_SESSION_ROLES`(`roles_env_name("TRANSPORT_")`, 없으면 `admin`, 빈 값은 역할 없음).
- 전달: 관리 BFF가 `x-transport-admin-roles`(쉼표 구분)로 싣는다. OpenAPI M8.1 형식 그대로다 — AppId `Transport-Admin`의
  `roles_header_name("Transport-Admin")` = `X-Transport-Admin-Roles`, 행위자 `actor_header_name("Transport-Admin")` =
  `X-Transport-Admin-Actor`(HTTP 헤더 이름은 대소문자를 가리지 않는다). 토큰이 맞은 요청에서만 읽는다(AC-14).
- 운영(`TRANSPORT_ADMIN_ROLES_REQUIRED=true`)에서는 헤더 누락·빈 값·형식 오류가 403이다(AC-15). 개발·시험에서는 누락만
  예전 단일 관리자(`admin`)로 본다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Literal

# --- kortravelcommon.admin_roles 1.7.0 사본(같은 이름·동작) -------------------------------------------

VIEWER = "viewer"
OPERATOR = "operator"
ADMIN = "admin"
BASELINE_ROLES: tuple[str, ...] = (VIEWER, OPERATOR, ADMIN)
ROLE_LABELS: Mapping[str, str] = {VIEWER: "조회자", OPERATOR: "운영자", ADMIN: "관리자"}
ROLES_ENV_SUFFIX = "ADMIN_SESSION_ROLES"

_ROLE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_RANK = {role: index for index, role in enumerate(BASELINE_ROLES)}


def roles_env_name(prefix: str) -> str:
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*_", prefix):
        raise ValueError("환경 변수 접두는 대문자와 밑줄로 끝나야 합니다")
    return prefix + ROLES_ENV_SUFFIX


def parse_roles(value: str | None, *, default: Iterable[str] | None,
                allowed: Iterable[str] | None = None) -> frozenset[str]:
    """쉼표 목록. 값이 없으면 `default`(None이면 빈 집합). 빈 문자열은 역할 없음. 형식 오류·허용 밖은 ValueError."""
    if value is None:
        return frozenset() if default is None else _validate(default, allowed)
    return _validate((part for part in value.split(",") if part.strip()), allowed)


def parse_session_roles(value: str | None, *, allowed: Iterable[str] | None = None) -> frozenset[str]:
    return parse_roles(value, default=(ADMIN,), allowed=allowed)


def parse_roles_header(value: str | None, *, allowed: Iterable[str] | None = None) -> frozenset[str]:
    """신뢰 프록시의 역할 헤더. 없으면 빈 집합(fail-closed)."""
    return parse_roles(value, default=None, allowed=allowed)


def _validate(roles: Iterable[str], allowed: Iterable[str] | None) -> frozenset[str]:
    if isinstance(roles, (str, bytes)):
        raise TypeError("역할 목록은 문자열 하나가 아니라 반복 가능한 이름 목록이어야 합니다")
    result = frozenset(_role_name(role.strip()) for role in roles)
    if allowed is not None:
        unknown = result - frozenset(allowed)
        if unknown:
            raise ValueError("허용하지 않은 역할: " + ", ".join(sorted(unknown)))
    return result


def _role_name(role: str) -> str:
    if not role.isascii() or not _ROLE.fullmatch(role.lower()):
        raise ValueError(f"역할 이름 형식이 아닙니다: {role!r}")
    return role.lower()


def expand_roles(granted: Iterable[str], *, implies: Mapping[str, str] | None = None) -> frozenset[str]:
    mapping = implies or {}
    roles = set(granted)
    for role in list(roles):
        rank = _RANK.get(mapping.get(role, role))
        if rank is not None:
            roles.update(BASELINE_ROLES[: rank + 1])
    return frozenset(roles)


def has_role(granted: Iterable[str], required: str, *, implies: Mapping[str, str] | None = None) -> bool:
    if not _ROLE.fullmatch(required):
        raise ValueError(f"역할 이름 형식이 아닙니다: {required!r}")
    return required in expand_roles(granted, implies=implies)


def role_labels(granted: Iterable[str], extra_labels: Mapping[str, str] | None = None) -> list[dict[str, str]]:
    """UI `AdminIdentity`의 `roles` 형식 `{key, label}`. 기준 역할 순서 뒤에 앱 역할을 이름순으로."""
    labels = {**ROLE_LABELS, **(extra_labels or {})}
    roles = set(granted)
    ordered = [role for role in BASELINE_ROLES if role in roles]
    ordered += sorted(roles - set(BASELINE_ROLES))
    return [{"key": role, "label": labels.get(role, role)} for role in ordered]


# --- Transport 경로별 최소 역할 --------------------------------------------------------------------------

Role = Literal["viewer", "operator", "admin"]
#: `roles_header_name("Transport-Admin")`(소문자 표기).
ROLES_HEADER = "x-transport-admin-roles"
#: 개발·시험에서 헤더가 없을 때의 역할(예전 단일 관리자).
LEGACY_ROLES: frozenset[str] = frozenset({ADMIN})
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


def request_roles(raw: str | None, *, required: bool) -> frozenset[str] | None:
    """요청 헤더 → 역할 집합. None이면 403(형식 오류·허용 밖·과대 길이, 운영에서 누락)."""
    if raw is None and not required:
        return LEGACY_ROLES
    if raw is not None and len(raw) > _MAX_HEADER_CHARS:
        return None
    try:
        roles = parse_roles_header(raw, allowed=BASELINE_ROLES)
    except (TypeError, ValueError):
        return None
    return roles or None  # 역할 없음(누락·빈 값)은 어떤 관리 경로도 통과하지 못한다.


def ordered(roles: Iterable[str]) -> list[str]:
    return [role for role in BASELINE_ROLES if role in set(roles)]
