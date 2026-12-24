"""공공기관이 하루의 끝을 24시로 적은 시각."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.services.transport_collection import _parse_provider_datetime


@pytest.mark.parametrize("value, expected", [
    ("2026-12-31T24:00:00", datetime(2026, 12, 31, 15, tzinfo=timezone.utc)),
    ("2026-12-31 24:00:00", datetime(2026, 12, 31, 15, tzinfo=timezone.utc)),
    ("2026.12.31 24:00", datetime(2026, 12, 31, 15, tzinfo=timezone.utc)),
    ("20261231240000", datetime(2026, 12, 31, 15, tzinfo=timezone.utc)),
    ("202612312400", datetime(2026, 12, 31, 15, tzinfo=timezone.utc)),
    ("2026-12-31 23:59:59", datetime(2026, 12, 31, 14, 59, 59, tzinfo=timezone.utc)),
    ("20261231235959", datetime(2026, 12, 31, 14, 59, 59, tzinfo=timezone.utc)),
    ("20261231", datetime(2026, 12, 30, 15, tzinfo=timezone.utc)),
    (None, None), ("", None), ("없음", None),
])
def test_provider_datetime(value: str | None, expected: datetime | None) -> None:
    assert _parse_provider_datetime(value, "Asia/Seoul") == expected
