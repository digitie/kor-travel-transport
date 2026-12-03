"""원천 형식 변경(schema drift) 감지와 기록.

provider 라이브러리가 파싱하는 원천은 라이브러리가 같은 검사를 한다(`<Lib>SchemaDriftError`). 이 모듈은
(1) transport가 원천 응답 dict를 직접 읽는 경로(VWorld 장소 검색·주소 좌표 변환 원문)의 키 검사와
(2) 라이브러리 drift 예외를 수집 실행 기록·실패 분류에 남기는 공용 도구를 둔다.

규칙(2026-12-02 휴게소 필드 개명 사고의 재발 방지): 행이 1개 이상인 응답에서, 선언한 필드의 alias가 **모든 행에서
하나도 없으면**(키 부재) 형식 변경이다. 키는 있는데 값이 빈 것은 정상이고, 일부 행에만 없는 것도 정상(희소 필드)이다.
처음 보는 키만으로는 실패시키지 않고 예외 메시지에 같이 싣는다. 메시지에는 키 이름만 담고 값은 담지 않는다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any
from urllib.parse import quote, unquote

#: drift 메시지에 싣는 "처음 보는 키"의 최대 개수.
UNEXPECTED_KEY_LIMIT = 10
#: 수집 실행(`collection_runs.error_message`)에 남기는 drift 메시지의 최대 길이.
RUN_ERROR_MESSAGE_LIMIT = 500
#: 형식 변경으로 실패한 실행·op의 고정 오류 코드(Dagster failure metadata `error_code`).
SOURCE_SCHEMA_DRIFT = "SOURCE_SCHEMA_DRIFT"
#: 원천 전체의 형식 변경으로 판정한 대상 영수증의 `parse_error` 앞머리. 대상별 실패 대기에 세지 않는다.
SOURCE_WIDE_DRIFT_PREFIX = SOURCE_SCHEMA_DRIFT + ": "
#: 라이브러리 drift 예외의 `code`(python-krex-api#23 등). 이름 관례 밖의 예외도 이 code면 형식 변경이다.
DRIFT_CODES = frozenset({"SCHEMA_DRIFT", "ENVELOPE_DRIFT"})
#: drift가 아니어도 문장을 남기는 transport 자체 예외. 문장은 transport가 필드 이름·비율만으로 만든다(원천 응답·URL 없음).
#: 채움률 게이트 차단(`FieldCompletenessDegradedError`, PR #326)은 실패 실행 기록에 degraded 필드 목록이 남아야 한다.
#: 모듈 순환을 피하려고 이름으로 본다.
#: 휴게소 축소·자연키 붕괴 가드는 건수·필드·확인 키를 실행 기록(`last_error`·`error_message`)에 남긴다(값·비밀 없음).
#: 축소 가드는 이 문장 앞머리(오류 이름)로 "처음 거부한 실행"을 찾는다.
OWN_MESSAGE_ERRORS = frozenset({
    "FieldCompletenessDegradedError", "ShrunkRestAreaReferenceCollectionError", "ShrunkRestAreaFoodCollectionError",
    "CollapsedRestAreaIdentityError",
})
_DRIFT_NAME = re.compile(r"\w*SchemaDriftError\b|\[(?:SCHEMA|ENVELOPE)_DRIFT\]")


class SourceSchemaDriftError(ValueError):
    """원천 응답(또는 SDK 모델)의 선언 필드가 응답 전체에서 사라졌다(형식 변경)."""

    def __init__(self, source: str, endpoint: str, missing: Mapping[str, tuple[str, ...]],
                 unexpected: tuple[str, ...]) -> None:
        self.source = source
        self.endpoint = endpoint
        self.missing = dict(missing)
        self.unexpected = unexpected
        missing_text = ", ".join(f"{name}({'|'.join(aliases)})" for name, aliases in self.missing.items())
        super().__init__(
            f"{source} 원천 형식 변경: {endpoint} 응답 모든 행에 필드 {missing_text} 키가 없습니다"
            f"; 처음 보는 키 [{', '.join(unexpected)}]"
        )


def check_schema_drift(
    source: str,
    endpoint: str,
    rows: Sequence[Any],
    fields: Mapping[str, tuple[str, ...]],
    *,
    known: Iterable[str] = (),
) -> None:
    """`fields`(필드 → 원천 키 alias)의 alias가 모든 행에서 없으면 :class:`SourceSchemaDriftError`.

    `known`은 읽지는 않지만 원천이 보내는 줄 아는 키다("처음 보는 키" 목록에서만 뺀다). 행이 없으면 검사하지 않는다.
    """
    mappings = [row for row in rows if isinstance(row, Mapping)]
    if not mappings:
        return
    present: set[str] = set()
    for row in mappings:
        present.update(str(key) for key in row)
    missing = {name: aliases for name, aliases in fields.items() if present.isdisjoint(aliases)}
    if not missing:
        return
    expected = {alias for aliases in fields.values() for alias in aliases} | set(known)
    unexpected = tuple(sorted(present - expected))[:UNEXPECTED_KEY_LIMIT]
    raise SourceSchemaDriftError(source, endpoint, missing, unexpected)


def is_schema_drift_error(exc: BaseException) -> bool:
    """transport 또는 provider 라이브러리의 형식 변경 예외인가.

    라이브러리끼리 공용 기반 클래스가 없어 이름 관례(`<Lib>SchemaDriftError`)나 `code`(:data:`DRIFT_CODES`)로 본다.
    """
    return (any(cls.__name__.endswith("SchemaDriftError") for cls in type(exc).__mro__)
            or getattr(exc, "code", None) in DRIFT_CODES)


def drift_label(exc: BaseException) -> str:
    """기록용 예외 표지: 이름, code가 drift면 `이름[CODE]`(문장만 보는 실패 분류가 알아보게)."""
    code = getattr(exc, "code", None)
    return f"{type(exc).__name__}[{code}]" if code in DRIFT_CODES else type(exc).__name__


def mentions_schema_drift(text: str | None) -> bool:
    """저장·전달된 문장(실행 기록, 예외 사슬이 끊긴 op 오류)에 형식 변경 예외 이름이 있는가."""
    return bool(text) and _DRIFT_NAME.search(text) is not None


def provider_secrets(settings: Any) -> tuple[str | None, ...]:
    """drift 메시지에서 가릴 제공기관 키들."""
    return tuple(getattr(settings, name, None) for name in (
        "data_go_kr_service_key", "public_parking_service_key", "kric_service_key", "kex_ex_api_key",
        "vworld_api_key", "kakao_rest_api_key"))


def _secret_forms(secrets: Iterable[str | None]) -> list[str]:
    """원문·URL 디코딩형·인코딩형·이중 인코딩형(긴 것부터) — Dagster 경계의 가림(`_secret_forms`)과 같은 규칙."""
    forms: set[str] = set()
    for secret in filter(None, secrets):
        for base in {secret, unquote(secret)}:
            encoded = quote(base, safe="")
            forms.update({base, encoded, quote(encoded, safe="")})
    return sorted(forms, key=len, reverse=True)


def run_error_message(exc: BaseException, *, secrets: Iterable[str | None] = ()) -> str:
    """수집 실행 실패에 남길 메시지. 형식 변경은 사라진 필드를 알 수 있게 메시지까지, 그 밖은 지금처럼 예외 이름만.

    다른 예외는 URL·서비스키가 섞일 수 있어 이름만 남긴다(기존 규칙). drift 메시지는 키 이름뿐이지만 혹시 섞인
    URL의 `serviceKey=` 값(`sanitize_upstream_error`)과 설정된 키의 모든 인코딩 형태를 가리고 길이를 자른다.
    """
    own = any(cls.__name__ in OWN_MESSAGE_ERRORS for cls in type(exc).__mro__)
    if not own and not is_schema_drift_error(exc):
        return type(exc).__name__
    from app.services.flight_status import sanitize_upstream_error

    text = sanitize_upstream_error(f"{type(exc).__name__ if own else drift_label(exc)}: {exc}", None)
    for form in _secret_forms(secrets):
        text = text.replace(form, "<redacted>")
    return text[:RUN_ERROR_MESSAGE_LIMIT]


def classified_error_name(exc: BaseException, bases: Iterable[type[BaseException]]) -> str | None:
    """`exc`가 속한 첫 기반 예외의 이름. 저장한 이름을 다시 읽어 분류하는 곳(인증·한도 대기 등)용이다.

    라이브러리가 하위 클래스(예: `SchemaDriftError(SchemaError)`)를 더해도 정확한 클래스 이름 비교가 분류를 놓치지 않게,
    저장할 때 `isinstance`로 기반 이름에 맞춘다. 해당 없으면 None.
    """
    return next((base.__name__ for base in bases if isinstance(exc, base)), None)


def is_source_wide_drift_record(error: str | None) -> bool:
    """대상 영수증의 실패가 원천 전체의 형식 변경으로 판정된 것인가(`SOURCE_WIDE_DRIFT_PREFIX`).

    그런 실패는 대상별 실패 대기에 세지 않는다 — 세면 원천이 고쳐진 뒤에도 그 대상이 최대 30일 불리지 않는다.
    한 대상에서만 반복되는 drift(그 대상 응답만 특이)는 접두어 없이 남아 대상 실패로 센다.
    """
    return bool(error) and error.startswith(SOURCE_WIDE_DRIFT_PREFIX)
