"""현대자동차 계정과 데이터 API에서 내 차에 필요한 호출만 부른다.

토큰과 차 식별자는 로그, 예외 문구, 호출 기록에 남기지 않는다. 오류는 사유(`kind`)와 번호(`code`)만 알린다.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, tzinfo
from math import isfinite
from typing import Any, Literal
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

import httpx
from kortravelcommon.ops.context import writing_var

ACCOUNT_URL = "https://prd.kr-ccapi.hyundai.com/api/v1/user/oauth2"
DATA_URL = "https://dev.kr-ccapi.hyundai.com/api/v1/car"
KST = ZoneInfo("Asia/Seoul")

#: 경고등 이름(저장·응답)과 현대자동차 경로 이름.
WARNINGS = {
    "low_fuel": "lowFuel", "tire_pressure": "tirePressure", "lamp": "lampWire", "smart_key_battery": "smartKeyBattery",
    "washer_fluid": "washerFluid", "brake_oil": "breakOil", "engine_oil": "engineOil",
}
#: 전기차와 수소차에 없는 경고등.
COMBUSTION_WARNINGS = frozenset({"low_fuel", "engine_oil"})
KINDS = {"GN": "gasoline", "HEV": "hybrid", "PHEV": "phev", "EV": "ev", "FCEV": "hydrogen"}
COMBUSTION = frozenset({"gasoline", "hybrid", "phev"})
CHARGEABLE = frozenset({"ev", "phev"})

#: auth는 사용자 토큰이 거절됨, client는 앱 인증(Client ID·Secret)이 거절됨, decrypt는 저장한 값을 풀지 못함,
#: unregistered는 개발자 콘솔의 프로젝트에 등록하지 않은 차다.
type ErrorKind = Literal["auth", "client", "consent", "decrypt", "no_data", "unavailable", "unregistered"]
_ERRORS: dict[str, ErrorKind] = {
    "4010": "auth", "4011": "auth", "4012": "auth",
    "5005": "consent", "4051": "unregistered",
    "4006": "no_data", "4041": "no_data", "4045": "no_data", "4046": "no_data", "5032": "no_data",
}
#: 거리 단위 번호를 km로 바꾸는 값. 피트, km, m, 마일 순서다.
_TO_KM = {0: 0.0003048, 1: 1.0, 2: 0.001, 3: 1.609344}


class HyundaiError(Exception):
    def __init__(self, kind: ErrorKind, code: str = "") -> None:
        super().__init__(kind)
        self.kind, self.code = kind, code


@dataclass(frozen=True, slots=True)
class Tokens:
    access: str = field(repr=False)
    #: 갱신 응답에는 없을 수 있다. 그때는 쓰던 값을 그대로 둔다.
    refresh: str | None = field(repr=False)
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class Car:
    provider_id: str = field(repr=False)
    name: str
    kind: str


@dataclass(frozen=True, slots=True)
class Reading:
    value: int | None
    at: datetime | None


@dataclass(frozen=True, slots=True)
class Charge:
    plug: str | None
    charging: bool | None
    at: datetime | None


def _hide_requests(record: logging.LogRecord) -> bool:
    """httpx의 요청 로그는 주소 전체를 적는다. 차 식별자가 경로에 있어 이 서비스의 줄은 버린다."""
    return "kr-ccapi.hyundai.com" not in record.getMessage()


logging.getLogger("httpx").addFilter(_hide_requests)


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if isfinite(number) and number >= 0 else None


def _km(value: Any, unit: Any) -> int | None:
    number, scale = _number(value), _number(unit)
    factor = _TO_KM.get(int(scale)) if scale is not None else None
    return None if number is None or factor is None else round(number * factor)


def _time(value: Any, zone: tzinfo = KST) -> datetime | None:
    try:
        return datetime.strptime(str(value), "%Y%m%d%H%M%S").replace(tzinfo=zone)
    except ValueError:
        return None


def _code(status: int, body: Mapping[str, Any]) -> str:
    """기록해도 되는 오류 번호. 숫자가 아닌 것은 응답 문구일 수 있어 HTTP 번호로 바꾼다."""
    code = str(body.get("errCode") or "")
    return code if code.isascii() and code.isdecimal() and len(code) <= 5 else f"http{status}"


class Hyundai:
    def __init__(self, client_id: str, client_secret: str, redirect_uri: str) -> None:
        self._client_id, self._client_secret, self.redirect_uri = client_id, client_secret, redirect_uri
        #: 시험에서만 바꾼다.
        self.transport: httpx.AsyncBaseTransport | None = None

    def authorize_url(self, state: str) -> str:
        return f"{ACCOUNT_URL}/authorize?" + urlencode({
            "response_type": "code", "client_id": self._client_id, "redirect_uri": self.redirect_uri, "state": state})

    async def _send(self, method: str, url: str, **options: Any) -> tuple[int, Mapping[str, Any]]:
        # 운영 콘솔의 외부 호출 기록은 경로를 저장한다. 차 식별자가 들어 있어 이 호출은 기록하지 않는다.
        quiet = writing_var.set(True)
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(8, connect=4), trust_env=False, follow_redirects=False,
                                         transport=self.transport) as http:
                response = await http.request(method, url, **options)
            body = response.json() if response.content else {}
        except (httpx.HTTPError, ValueError):
            raise HyundaiError("unavailable") from None
        finally:
            writing_var.reset(quiet)
        return response.status_code, body if isinstance(body, dict) else {}

    async def _token(self, form: dict[str, str]) -> Mapping[str, Any]:
        status, body = await self._send("POST", f"{ACCOUNT_URL}/token", auth=(self._client_id, self._client_secret),
                                        data={**form, "redirect_uri": self.redirect_uri})
        if status == 200 and "errCode" not in body:
            return body
        code = _code(status, body)
        # 사용자 토큰을 탓하는 코드가 없는 401은 앱 인증이 틀린 것으로 본다. 연결을 만료로 굳히지 않기 위해서다.
        if status == 401 and code not in {"4003", "4011", "4012"}:
            raise HyundaiError("client", code)
        rejected = status in (400, 401, 403) or code in {"4002", "4003", "4010", "4011", "4012"}
        raise HyundaiError("auth" if rejected else "unavailable", code)

    def _issued(self, body: Mapping[str, Any]) -> Tokens:
        access, refresh, seconds = body.get("access_token"), body.get("refresh_token"), _number(body.get("expires_in"))
        if not isinstance(access, str) or not access:
            raise HyundaiError("unavailable")
        return Tokens(access, refresh if isinstance(refresh, str) and refresh else None,
                      datetime.now(KST) + timedelta(seconds=min(seconds or 3600, 86400)))

    async def exchange(self, code: str) -> Tokens:
        return self._issued(await self._token({"grant_type": "authorization_code", "code": code}))

    async def refresh(self, refresh_token: str) -> Tokens:
        return self._issued(await self._token({"grant_type": "refresh_token", "refresh_token": refresh_token}))

    async def revoke(self, access_token: str) -> None:
        await self._token({"grant_type": "delete", "access_token": access_token})

    async def _get(self, token: str, path: str) -> Mapping[str, Any]:
        status, body = await self._send("GET", f"{DATA_URL}{path}", headers={"Authorization": f"Bearer {token}"})
        if status == 200 and not body.get("errCode"):
            return body
        code = _code(status, body)
        raise HyundaiError("auth" if status == 401 else _ERRORS.get(code, "unavailable"), code)

    async def cars(self, token: str) -> list[Car]:
        """등록한 차. 차가 없다는 답(4046)만 빈 목록이다. 줄 자료가 없다는 답(4045)은 `no_data`로 알린다."""
        try:
            items = (await self._get(token, "/profile/carlist")).get("cars")
        except HyundaiError as error:
            if error.code == "4046":
                return []
            # 지원하지 않는 차나 서비스 해지 같은 답은 목록에서는 차가 없다는 뜻이 아니다.
            if error.kind == "no_data" and error.code != "4045":
                raise HyundaiError("unavailable", error.code) from None
            raise
        if not isinstance(items, list):
            raise HyundaiError("unavailable")
        found = []
        for item in items:
            identifier = item.get("carId") if isinstance(item, dict) else None
            if not isinstance(identifier, str) or not identifier:
                continue
            names = (item.get(key) for key in ("carNickname", "carSellname", "carName"))
            name = next((value.strip() for value in names if isinstance(value, str) and value.strip()), "내 차")
            found.append(Car(identifier, name[:60], KINDS.get(str(item.get("carType")).upper(), "unknown")))
        return found

    async def _status(self, token: str, car: str, path: str) -> Mapping[str, Any]:
        return await self._get(token, f"/status/{quote(car, safe='')}{path}")

    async def driving_range(self, token: str, car: str) -> Reading:
        body = await self._status(token, car, "/dte")
        # 플러그인 하이브리드는 기름과 전기를 합친 거리가 따로 온다.
        total = _km(body.get("phevTotalValue"), body.get("phevTotalUnit"))
        return Reading(total or _km(body.get("value"), body.get("unit")), _time(body.get("timestamp")))

    async def odometer(self, token: str, car: str) -> Reading:
        items = (await self._status(token, car, "/odometer")).get("odometers")
        rows = [item for item in items if isinstance(item, dict)] if isinstance(items, list) else []
        last = max(rows, key=lambda item: str(item.get("timestamp") or ""), default={})
        # 같은 전송인데도 주행 가능 거리의 시각은 한국 시각이고 누적 거리의 시각은 UTC다.
        # 차 한 대의 응답으로 확인했다. 한국 시각으로 보내는 차가 있으면 앞날이 되므로 그때는 시각만 비운다.
        at = _time(last.get("timestamp"), UTC)
        if at is not None and at > datetime.now(UTC) + timedelta(minutes=5):
            at = None
        return Reading(_km(last.get("value"), last.get("unit")), at)

    # 배터리와 충전의 시각은 실제 값을 본 적이 없다. 한국 시각으로 읽지만 UTC일 수도 있다.
    async def battery(self, token: str, car: str) -> Reading:
        body = await self._status(token, car, "/ev/battery")
        percent = _number(body.get("soc"))
        return Reading(round(percent) if percent is not None and percent <= 100 else None, _time(body.get("timestamp")))

    async def charge(self, token: str, car: str) -> Charge:
        body = await self._status(token, car, "/ev/charging")
        plug = _number(body.get("batteryPlugin"))
        charging = body.get("batteryCharge")
        return Charge({0: "none", 1: "fast", 2: "slow"}.get(int(plug)) if plug is not None else None,
                      charging if isinstance(charging, bool) else None, _time(body.get("timestamp")))

    async def warning(self, token: str, car: str, name: str) -> bool | None:
        body = await self._get(token, f"/status/warning/{quote(car, safe='')}/{WARNINGS[name]}")
        status = body.get("status")
        return status if isinstance(status, bool) else None
