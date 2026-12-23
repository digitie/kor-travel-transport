"""DB 오류 문장에 조회 값(좌표, 검색어)을 싣지 않는다."""
import os
import traceback

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db.session import create_engine_and_session_factory

POSTGRES_URL = os.getenv("TEST_DATABASE_URL", "")
URLS = ["sqlite+aiosqlite:///:memory:", pytest.param(POSTGRES_URL, id="postgresql", marks=pytest.mark.skipif(
    not POSTGRES_URL.startswith("postgres"), reason="PostgreSQL TEST_DATABASE_URL 필요"))]
STATEMENT = text("SELECT 1 FROM no_such_table WHERE name = :query AND latitude > :latitude")
VALUES = {"query": "찾는-장소-이름", "latitude": 37.123456}


def _assert_no_values(error: DBAPIError) -> None:
    written = "".join(traceback.format_exception(error))
    assert "no_such_table" in written  # 문장과 원인은 그대로 남아 무엇이 실패했는지 알 수 있다.
    assert not [value for value in VALUES.values() if str(value) in written or str(value) in repr(error)]


@pytest.mark.parametrize("url", URLS)
@pytest.mark.parametrize("collector", [False, True], ids=["api", "collector"])
async def test_database_errors_do_not_carry_query_values(url: str, collector: bool) -> None:
    engine, session_factory = create_engine_and_session_factory(url, collector=collector)
    try:
        async with session_factory() as session:
            with pytest.raises(DBAPIError) as failure:
                await session.execute(STATEMENT, VALUES)
    finally:
        await engine.dispose()
    _assert_no_values(failure.value)
