"""지도 범위와 중심의 질의(공용 OpenAPI 규약 M6).

`min_lon`…`max_lat`과 `center_lon`, `center_lat`이 정본이고, 옛 이름(`min_longitude` 등)도 받는다. 한 요청에는 한 벌만 쓴다. 섞으면
400이고, 일부만 주거나 값이 틀리면 422다.
"""

from __future__ import annotations

from typing import Annotated, NamedTuple

from fastapi import HTTPException, Query, Request
from pydantic import FiniteFloat

Bounds = tuple[float, float, float, float]
_OLD = "옛 이름. 새 이름과 함께 보내지 않는다."
_BOUND = "지도 범위. 네 경계를 모두 지정한다."
_CENTER = "지도 중심. 경도와 위도를 함께 지정한다."
Longitude = Annotated[FiniteFloat | None, Query(ge=-180, le=180, description=_BOUND)]
Latitude = Annotated[FiniteFloat | None, Query(ge=-90, le=90, description=_BOUND)]
CenterLongitude = Annotated[FiniteFloat | None, Query(ge=-180, le=180, description=_CENTER)]
CenterLatitude = Annotated[FiniteFloat | None, Query(ge=-90, le=90, description=_CENTER)]
OldLongitude = Annotated[FiniteFloat | None, Query(ge=-180, le=180, description=_OLD, deprecated=True)]
OldLatitude = Annotated[FiniteFloat | None, Query(ge=-90, le=90, description=_OLD, deprecated=True)]


class Center(NamedTuple):
    longitude: float
    latitude: float


_NEW_NAMES = {"min_lon", "min_lat", "max_lon", "max_lat", "center_lon", "center_lat"}
_OLD_NAMES = {"min_longitude", "min_latitude", "max_longitude", "max_latitude", "center_longitude", "center_latitude"}


def _one(request: Request, new: tuple, old: tuple, detail: str) -> tuple | None:
    """완전한 한 벌. 둘 다 비면 None이다."""
    names = request.query_params.keys()
    if names & _NEW_NAMES and names & _OLD_NAMES:
        raise HTTPException(400, "지도 범위와 중심은 새 이름(min_lon 등)과 옛 이름(min_longitude 등)을 섞어 보낼 수 없습니다.")
    given = new if any(value is not None for value in new) else old
    if None not in given:
        return given
    if any(value is not None for value in given):
        raise HTTPException(422, detail)
    return None


def map_bounds(
    request: Request,
    min_lon: Longitude = None, min_lat: Latitude = None, max_lon: Longitude = None, max_lat: Latitude = None,
    min_longitude: OldLongitude = None, min_latitude: OldLatitude = None,
    max_longitude: OldLongitude = None, max_latitude: OldLatitude = None,
) -> Bounds | None:
    return _one(request, (min_lon, min_lat, max_lon, max_lat), (min_longitude, min_latitude, max_longitude, max_latitude),
                "지도 범위는 최소·최대 경도와 위도를 모두 지정해야 합니다.")


def map_center(
    request: Request,
    center_lon: CenterLongitude = None, center_lat: CenterLatitude = None,
    center_longitude: OldLongitude = None, center_latitude: OldLatitude = None,
) -> Center | None:
    found = _one(request, (center_lon, center_lat), (center_longitude, center_latitude),
                 "지도 중심은 경도와 위도를 함께 지정해야 합니다.")
    return Center(*found) if found else None
