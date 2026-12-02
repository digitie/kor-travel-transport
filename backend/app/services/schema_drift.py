"""원천 형식 변경(schema drift) 감지 — transport가 원천 응답을 직접 읽는 곳에서만 쓴다.

provider 라이브러리가 파싱하는 원천은 라이브러리가 같은 검사를 한다(`<Lib>SchemaDriftError`). 여기는 transport가
원천 JSON을 직접 `.get()`으로 읽는 경로(인천공항 비행편 원문, 카카오·VWorld 검색 원문)용이다.

규칙(2026-12-02 휴게소 필드 개명 사고의 재발 방지): 행이 1개 이상인 응답에서, 선언한 필드의 alias가 **모든 행에서
하나도 없으면**(키 부재) 형식 변경이다. 키는 있는데 값이 빈 것은 정상이고, 일부 행에만 없는 것도 정상(희소 필드)이다.
처음 보는 키만으로는 실패시키지 않고 예외 메시지에 같이 싣는다. 메시지에는 키 이름만 담고 값은 담지 않는다.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

#: drift 메시지에 싣는 "처음 보는 키"의 최대 개수.
UNEXPECTED_KEY_LIMIT = 10
#: 수집 실행(`collection_runs.error_message`)에 남기는 drift 메시지의 최대 길이.
RUN_ERROR_MESSAGE_LIMIT = 500
_DRIFT_RECORD = re.compile(r"^\w*SchemaDriftError(?::|$)")


class SourceSchemaDriftError(ValueError):
    """원천 응답의 선언 필드가 응답 전체에서 사라졌다(형식 변경).

    `ValueError` 아래에 둔다 — 비행편·공휴일처럼 원천 응답 해석 실패를 `ValueError`로 받아 `upstream_error`로
    돌리는 기존 경로가 그대로 오류로 드러낸다(조용한 빈 결과가 아니다).
    """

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

    라이브러리끼리 공용 기반 클래스가 없어 이름 관례(`<Lib>SchemaDriftError`)로 본다.
    """
    return any(cls.__name__.endswith("SchemaDriftError") for cls in type(exc).__mro__)


def run_error_message(exc: BaseException, *, secrets: Iterable[str | None] = ()) -> str:
    """수집 실행 실패에 남길 메시지. 형식 변경은 사라진 필드를 알 수 있게 메시지까지, 그 밖은 지금처럼 예외 이름만.

    다른 예외는 URL·서비스키가 섞일 수 있어 이름만 남긴다(기존 규칙). drift 메시지는 키 이름뿐이지만 혹시 섞인
    비밀 값은 가리고 길이를 자른다.
    """
    if not is_schema_drift_error(exc):
        return type(exc).__name__
    text = f"{type(exc).__name__}: {exc}"
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text[:RUN_ERROR_MESSAGE_LIMIT]


def classified_error_name(exc: BaseException, bases: Iterable[type[BaseException]]) -> str | None:
    """`exc`가 속한 첫 기반 예외의 이름. 저장한 이름을 다시 읽어 분류하는 곳(인증·한도 대기 등)용이다.

    라이브러리가 하위 클래스(예: `SchemaDriftError(SchemaError)`)를 더해도 정확한 클래스 이름 비교가 분류를 놓치지 않게,
    저장할 때 `isinstance`로 기반 이름에 맞춘다. 해당 없으면 None.
    """
    return next((base.__name__ for base in bases if isinstance(exc, base)), None)


def is_schema_drift_record(error: str | None) -> bool:
    """저장한 실패 이름·메시지(`run_error_message` 결과)가 형식 변경인가.

    형식 변경은 원천 전체의 문제다. 대상별 실패 대기(지수 backoff)나 대상별 캐시에 세지 않는 데 쓴다.
    """
    return bool(error) and _DRIFT_RECORD.match(error) is not None
