"""내 차(현대자동차 블루링크) 연결. 공개 Fuel·EV 로그인 사용자 가운데 허용한 계정만 쓴다.

설정이 비어 있거나, 로그인하지 않았거나, 허용하지 않은 계정이면 없는 주소처럼 404다.
값은 차가 시동을 끌 때 보낸 것이다. 마지막 값을 저장해 두고 `REUSE` 안에는 다시 부르지 않는다.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any, Literal, cast
from uuid import UUID

from fastapi import HTTPException, Request
from kortravelcommon.secrets import SecretDecryptError
from kortravelcommon.service_login.credentials import Denied, credential
from kortravelcommon.service_login.models import MapGrant, MapUser
from kortravelcommon.service_login.settings import Settings as LoginSettings
from kortravelcommon.service_login.store import StoreUnavailable, create_engine
from sqlalchemy import ColumnElement, and_, delete, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.time_utils import now_utc
from app.models import MyCarConnection, MyCarGrant, MyCarVehicle
from app.schemas import MyCarItem, MyCarState
from app.services.hyundai import (
    CHARGEABLE,
    COMBUSTION,
    COMBUSTION_WARNINGS,
    WARNINGS,
    Car,
    Charge,
    Hyundai,
    HyundaiError,
    Reading,
    Tokens,
)
from app.services.my_car_keys import MyCarCipher

logger = logging.getLogger(__name__)

CALLBACK = "/v1/my-car/callback"
#: 저장한 값을 다시 쓰는 시간.
REUSE = timedelta(minutes=10)
#: "다시 읽기"를 다시 누를 수 있는 간격.
REFRESH_INTERVAL = timedelta(minutes=1)
#: 현대자동차 로그인을 마칠 때까지, 그리고 돌아온 화면이 교환권을 낼 때까지의 시간.
STATE_LIFETIME = timedelta(minutes=10)
TICKET_LIFETIME = timedelta(minutes=2)
#: 화면이 읽기를 기다리는 시간(초). 넘으면 저장한 값을 주고 읽기는 뒤에서 마친다.
WAIT_SECONDS = 12.0
SWEEP_SECONDS = 86400.0

type Client = Literal["fuel", "ev", "fuel-android"]
CLIENTS = ("fuel", "ev", "fuel-android")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _useless() -> ColumnElement[bool]:
    """지울 일회용 값. 지난 state는 늦게 돌아온 사람을 시작한 앱으로 보내려고 하루 더 둔다. 비밀은 들어 있지 않다."""
    return or_(and_(MyCarGrant.code.is_not(None), MyCarGrant.expires_at <= now_utc()),
               MyCarGrant.expires_at <= now_utc() - timedelta(days=1))


def hidden() -> HTTPException:
    return HTTPException(404, "Not Found")


@dataclass(frozen=True, slots=True)
class Caller:
    user_id: UUID
    client: Client


@dataclass(slots=True)
class _CarValues:
    """한 차에서 읽은 값. 일시 오류로 못 읽은 값은 `HyundaiError`로 두고 저장한 값을 지우지 않는다."""

    car: Car
    range: Reading | HyundaiError | None = None
    odometer: Reading | HyundaiError | None = None
    battery: Reading | HyundaiError | None = None
    charge: Charge | HyundaiError | None = None
    #: 경고등마다 켜짐, 꺼짐, 답 없음(None).
    lights: dict[str, bool | None] = field(default_factory=dict)
    #: 정보 제공 동의가 없다고 답했다. 이번에 새로 읽은 값만 남기고 저장한 값을 지운다.
    denied: bool = False


class MyCar:
    def __init__(self, settings: Settings, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions
        self._login: LoginSettings | None = None
        self._login_engine: AsyncEngine | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self.allowed = frozenset(UUID(item) for item in settings.transport_my_car_allowed_users.split(",") if item)
        secret = settings.transport_my_car_client_secret
        client_id = (settings.transport_my_car_client_id or "").strip()
        client_secret = secret.get_secret_value().strip() if secret else ""
        cipher = MyCarCipher.load(settings)
        if not (client_id and client_secret and self.allowed):
            return
        try:
            login = LoginSettings.load("transport")
        except ValueError:
            login = None
        if login is None or cipher is None:
            logger.warning("내 차 연결이 꺼져 있습니다. 로그인 설정과 암호화 키를 확인하세요.")
            return
        self._login, self._cipher = login, cipher
        self.hyundai = Hyundai(client_id, client_secret, f"https://fuel-api.{login.domain}{CALLBACK}")

    # --- 사용자 확인 --------------------------------------------------------------------------------

    def _login_db(self) -> AsyncSession:
        if self._login_engine is None:
            assert self._login is not None
            self._login_engine = create_engine(self._login)
        return AsyncSession(self._login_engine)

    async def caller(self, request: Request) -> Caller:
        client = request.path_params.get("client", "")
        if self._login is None or client not in CLIENTS:
            raise hidden()
        client = cast(Client, client)
        origins = request.headers.getlist("origin")
        if client == "fuel-android":
            trusted = not origins
        else:
            own = [self._login.target(client).removesuffix("/#")]
            trusted = origins == own or (request.method == "GET" and not origins)
        try:
            token = credential(request, client)[1] if trusted else None
        except Denied:
            token = None
        if token is None:
            raise hidden()
        try:
            async with self._login_db() as db:
                user_id = await db.scalar(select(MapGrant.user_id).where(
                    MapGrant.digest == _digest(token), MapGrant.client == client, MapGrant.kind == "session",
                    MapGrant.expires_at > func.now()))
        except (StoreUnavailable, SQLAlchemyError, OSError, TimeoutError):
            raise HTTPException(503, "로그인을 확인하지 못했습니다.") from None
        if user_id not in self.allowed:
            raise hidden()
        return Caller(cast(UUID, user_id), client)

    # --- 연결 -------------------------------------------------------------------------------------

    def _target(self, client: Client) -> str:
        if client == "fuel-android":
            return "digitie-fuel://car?"
        assert self._login is not None
        return self._login.target(client)

    async def connect(self, caller: Caller) -> str:
        state = secrets.token_urlsafe(32)
        async with self._sessions.begin() as db:
            await db.execute(delete(MyCarGrant).where(or_(MyCarGrant.user_id == caller.user_id, _useless())))
            db.add(MyCarGrant(digest=_digest(state), user_id=caller.user_id, client=caller.client,
                              expires_at=now_utc() + STATE_LIFETIME))
        return self.hyundai.authorize_url(state)

    async def callback(self, state: str, code: str | None) -> str:
        """현대자동차에서 돌아온 브라우저를 처음 화면으로 보낸다. 여기에는 로그인 쿠키가 오지 않는다.

        인증 코드는 바로 쓰지 않는다. 연결을 시작한 사용자가 `finish`로 교환권을 내야 토큰을 받는다.
        """
        if self._login is None:
            raise hidden()
        async with self._sessions.begin() as db:
            row = (await db.execute(delete(MyCarGrant).where(
                MyCarGrant.digest == _digest(state), MyCarGrant.code.is_(None),
            ).returning(MyCarGrant.user_id, MyCarGrant.client, MyCarGrant.expires_at))).one_or_none()
            target = self._target(row.client if row else "fuel")
            if row is None or row.expires_at <= now_utc():
                return target + "car_error=expired"
            if not code or len(code) > 4096:
                return target + "car_error=denied"
            ticket = secrets.token_urlsafe(32)
            db.add(MyCarGrant(digest=_digest(ticket), user_id=row.user_id, client=row.client,
                              code=self._cipher.seal(row.user_id, code), expires_at=now_utc() + TICKET_LIFETIME))
        return target + "car_code=" + ticket

    async def finish(self, caller: Caller, ticket: str) -> MyCarState:
        async with self._sessions.begin() as db:
            code = await db.scalar(delete(MyCarGrant).where(
                MyCarGrant.digest == _digest(ticket), MyCarGrant.user_id == caller.user_id,
                MyCarGrant.client == caller.client, MyCarGrant.code.is_not(None), MyCarGrant.expires_at > now_utc(),
            ).returning(MyCarGrant.code))
        if code is None:
            raise HTTPException(409, "연결 시간이 지났습니다. 다시 연결해 주세요.")
        try:
            tokens = await self.hyundai.exchange(self._cipher.open(caller.user_id, code))
        except (HyundaiError, SecretDecryptError):
            raise HTTPException(502, "현대자동차에 연결하지 못했습니다. 다시 시도해 주세요.") from None
        if tokens.refresh is None:
            raise HTTPException(502, "현대자동차에 연결하지 못했습니다. 다시 시도해 주세요.")
        async with self._sessions.begin() as db:
            # 다시 연결하면 차와 고른 기름 종류를 그대로 둔다. 없어진 차는 아래 읽기가 지운다.
            row = await self._locked(db, MyCarConnection.user_id == caller.user_id)
            if row is None:
                row = MyCarConnection(user_id=caller.user_id, created_at=now_utc())
                db.add(row)
            self._store(row, tokens)
            row.expired, row.notice, row.read_at = False, None, now_utc()
            await db.flush()
            connection_id = row.id
        await self._wait(self._load(connection_id))
        return await self._state(caller.user_id)

    async def disconnect(self, user_id: UUID) -> None:
        """우리 쪽 토큰과 차 정보를 먼저 지우고, 현대자동차의 토큰 삭제를 부른다. 그 호출이 실패해도 끝낸다."""
        async with self._sessions.begin() as db:
            row = await self._locked(db, MyCarConnection.user_id == user_id)
            await db.execute(delete(MyCarGrant).where(MyCarGrant.user_id == user_id))
            if row is None:
                return
            access, refresh, expires_at = row.access_token, row.refresh_token, row.access_expires_at
            await db.execute(delete(MyCarVehicle).where(MyCarVehicle.connection_id == row.id))
            await db.execute(delete(MyCarConnection).where(MyCarConnection.id == row.id))

        async def revoke() -> None:
            try:
                try:
                    if expires_at <= now_utc():
                        raise HyundaiError("auth")
                    await self.hyundai.revoke(self._cipher.open(user_id, access))
                except HyundaiError as error:
                    if error.kind != "auth":
                        raise
                    # 만료 전이라도 거절될 수 있다. 한 번만 갱신해 다시 해지한다.
                    tokens = await self.hyundai.refresh(self._cipher.open(user_id, refresh))
                    await self.hyundai.revoke(tokens.access)
            except (HyundaiError, SecretDecryptError) as error:
                logger.warning("my_car_revoke_failed kind=%s", getattr(error, "kind", "decrypt"))

        await self._wait(revoke())

    # --- 조회 -------------------------------------------------------------------------------------

    async def read(self, caller: Caller, *, force: bool = False) -> MyCarState:
        interval = REFRESH_INTERVAL if force else REUSE
        async with self._sessions.begin() as db:
            # 창을 여러 개 열어도 하나만 현대자동차를 부른다.
            claimed = await db.scalar(update(MyCarConnection).where(
                MyCarConnection.user_id == caller.user_id, MyCarConnection.expired.is_(False),
                or_(MyCarConnection.read_at.is_(None), MyCarConnection.read_at <= now_utc() - interval),
            ).values(read_at=now_utc()).returning(MyCarConnection.id))
        if claimed is not None:
            await self._wait(self._load(claimed))
        state = await self._state(caller.user_id)
        if force and claimed is None and state.state == "connected":
            raise HTTPException(429, "방금 읽었습니다. 잠시 뒤 다시 읽어 주세요.",
                                headers={"Retry-After": str(int(REFRESH_INTERVAL.total_seconds()))})
        return state

    async def _state(self, user_id: UUID) -> MyCarState:
        async with self._sessions() as db:
            row = await db.scalar(select(MyCarConnection).where(MyCarConnection.user_id == user_id))
            if row is None:
                return MyCarState(state="none", notice=None, listed=False, cars=[])
            cars = await db.scalars(select(MyCarVehicle).where(MyCarVehicle.connection_id == row.id)
                                    .order_by(MyCarVehicle.position, MyCarVehicle.id))
            return MyCarState(state="expired" if row.expired else "connected", notice=cast(Any, row.notice),
                              listed=row.listed, cars=[MyCarItem.model_validate(car) for car in cars])

    async def change(self, caller: Caller, car_id: UUID, values: dict[str, Any]) -> MyCarState:
        async with self._sessions.begin() as db:
            row = await self._locked(db, MyCarConnection.user_id == caller.user_id)
            cars = [] if row is None else list(await db.scalars(
                select(MyCarVehicle).where(MyCarVehicle.connection_id == row.id)))
            car = next((item for item in cars if item.id == car_id), None)
            if car is None:
                raise HTTPException(410, "차를 찾을 수 없습니다.")
            if "fuel" in values:
                if car.kind in ("ev", "hydrogen"):
                    raise HTTPException(422, "기름을 쓰지 않는 차입니다.")
                car.fuel = values["fuel"]
            if values.get("primary"):
                for item in cars:
                    item.is_primary = item is car
        return await self._state(caller.user_id)

    # --- 현대자동차 읽기 -----------------------------------------------------------------------------

    @staticmethod
    async def _locked(db: AsyncSession, condition: Any) -> MyCarConnection | None:
        return await db.scalar(select(MyCarConnection).where(condition).with_for_update())

    def _store(self, row: MyCarConnection, tokens: Tokens) -> None:
        row.access_token = self._cipher.seal(row.user_id, tokens.access)
        row.access_expires_at = tokens.expires_at
        if tokens.refresh is not None:
            row.refresh_token = self._cipher.seal(row.user_id, tokens.refresh)

    async def _access(self, connection_id: UUID, *, rejected: str | None = None) -> str | None:
        """쓸 수 있는 접근 토큰. 연결 행을 잠그고 갱신하므로 갱신 토큰을 동시에 두 번 쓰지 않는다."""
        async with self._sessions.begin() as db:
            row = await self._locked(db, MyCarConnection.id == connection_id)
            if row is None or row.expired:
                return None
            try:
                access = self._cipher.open(row.user_id, row.access_token)
                if access != rejected and row.access_expires_at > now_utc() + timedelta(minutes=1):
                    return access
                tokens = await self.hyundai.refresh(self._cipher.open(row.user_id, row.refresh_token))
            except SecretDecryptError:
                row.expired = True
                return None
            except HyundaiError as error:
                if error.kind != "auth":
                    raise
                row.expired = True
                return None
            self._store(row, tokens)
            return tokens.access

    async def _load(self, connection_id: UUID) -> None:
        cars: list[_CarValues] | None = None
        notice: str | None = None
        try:
            token = await self._access(connection_id)
            if token is None:
                return
            try:
                found = await self.hyundai.cars(token)
            except HyundaiError as error:
                if error.kind != "auth":
                    raise
                token = await self._access(connection_id, rejected=token)
                if token is None:
                    return
                found = await self.hyundai.cars(token)
            gate = asyncio.Semaphore(6)
            cars = list(await asyncio.gather(*(self._read_car(gate, token, car) for car in found)))
            # 거리는 모든 차가 보내는 값이라, 이 값으로 읽기가 됐는지 본다.
            failed = any(isinstance(item.range, HyundaiError) and item.range.kind != "no_data" for item in cars)
            notice = "consent" if any(item.denied for item in cars) else "read_failed" if failed else None
        except HyundaiError as error:
            notice = "consent" if error.kind == "consent" else "read_failed"
        if notice:
            logger.warning("my_car_read_failed kind=%s", notice)
        async with self._sessions.begin() as db:
            row = await self._locked(db, MyCarConnection.id == connection_id)
            if row is None:
                return  # 읽는 동안 연결을 끊었다.
            row.notice = notice
            if cars is not None:
                row.listed = True
                await self._save(db, row, cars)
            elif notice == "consent":  # 목록부터 거절됐다. 일시 오류와 달리 앞의 값을 두지 않는다.
                row.listed = False
                await db.execute(delete(MyCarVehicle).where(MyCarVehicle.connection_id == row.id))

    async def _read_car(self, gate: asyncio.Semaphore, token: str, car: Car) -> _CarValues:
        async def one[T](call: Coroutine[Any, Any, T]) -> T | HyundaiError:
            async with gate:
                try:
                    return await call
                except HyundaiError as error:
                    return error

        api, identifier = self.hyundai, car.provider_id
        names = [name for name in WARNINGS
                 if car.kind in COMBUSTION or car.kind == "unknown" or name not in COMBUSTION_WARNINGS]
        values = _CarValues(car)
        (values.range, values.odometer), lights = await asyncio.gather(
            asyncio.gather(one(api.driving_range(token, identifier)), one(api.odometer(token, identifier))),
            asyncio.gather(*(one(api.warning(token, identifier, name)) for name in names)))
        if car.kind in CHARGEABLE:
            values.battery, values.charge = await asyncio.gather(
                one(api.battery(token, identifier)), one(api.charge(token, identifier)))
        values.denied = any(isinstance(item, HyundaiError) and item.kind == "consent" for item in (
            values.range, values.odometer, values.battery, values.charge, *lights))
        values.lights = {name: light if isinstance(light, bool) else None for name, light in zip(names, lights, strict=True)}
        return values

    async def _save(self, db: AsyncSession, row: MyCarConnection, cars: list[_CarValues]) -> None:
        stored: dict[str, MyCarVehicle] = {}
        for item in await db.scalars(select(MyCarVehicle).where(MyCarVehicle.connection_id == row.id)):
            with suppress(SecretDecryptError):
                stored[self._cipher.open(row.user_id, item.provider_id)] = item
                continue
            await db.delete(item)
        kept: list[MyCarVehicle] = []
        for position, values in enumerate(cars):
            car = stored.pop(values.car.provider_id, None)
            if car is None:
                car = MyCarVehicle(connection_id=row.id, provider_id=self._cipher.seal(row.user_id, values.car.provider_id),
                                   is_primary=False)
                db.add(car)
            car.position, car.name, car.kind = position, values.car.name, values.car.kind
            # 답이 오지 않은 등은 앞 상태를 지키고, 모르는 것이 있음을 함께 적는다.
            before = [] if values.denied else car.warnings or []
            lit = [name for name, light in values.lights.items() if light or (light is None and name in before)]
            known = any(light is not None for light in values.lights.values())
            car.warnings = lit if lit or known else None
            car.warnings_unknown = None in values.lights.values()
            for name, column, at in (("range", "range_km", "range_at"), ("odometer", "odometer_km", "odometer_at"),
                                    ("battery", "battery_percent", "battery_at")):
                reading = getattr(values, name)
                if isinstance(reading, HyundaiError) and reading.kind != "no_data" and not values.denied:
                    continue
                fresh = reading if isinstance(reading, Reading) and reading.value is not None else None
                setattr(car, column, fresh.value if fresh else None)
                setattr(car, at, fresh.at if fresh else None)
            if not isinstance(values.charge, HyundaiError) or values.charge.kind == "no_data" or values.denied:
                charge = values.charge if isinstance(values.charge, Charge) else Charge(None, None, None)
                car.plug, car.charging, car.charge_at = charge.plug, charge.charging, charge.at
            kept.append(car)
        for item in stored.values():
            await db.delete(item)
        if kept and not any(car.is_primary for car in kept):
            kept[0].is_primary = True

    # --- 수명 -------------------------------------------------------------------------------------

    async def _wait(self, call: Coroutine[Any, Any, None]) -> None:
        """요청이 끊기거나 늦어도 읽기를 중간에 멈추지 않는다. 바뀐 갱신 토큰을 잃지 않기 위해서다."""
        task = asyncio.create_task(call)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        done, _ = await asyncio.wait({task}, timeout=WAIT_SECONDS)
        if done:
            task.result()

    async def sweep(self) -> None:
        """로그인 사용자가 사라졌거나 허용에서 빠진 연결을 끊는다. 이 서비스에는 따로 탈퇴 흐름이 없다."""
        async with self._sessions() as db:
            users = set(await db.scalars(select(MyCarConnection.user_id)))
        if users:
            async with self._login_db() as login:
                known = set(await login.scalars(select(MapUser.id).where(MapUser.id.in_(users))))
            for user_id in users - (known & self.allowed):
                await self.disconnect(user_id)
        async with self._sessions.begin() as db:
            await db.execute(delete(MyCarGrant).where(_useless()))

    async def _keep_sweeping(self) -> None:
        while True:
            try:
                await self.sweep()
            except (StoreUnavailable, SQLAlchemyError, OSError, TimeoutError):
                logger.warning("my_car_sweep_failed")
            await asyncio.sleep(SWEEP_SECONDS)

    @asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        if self._login is None:
            yield
            return
        sweeping = asyncio.create_task(self._keep_sweeping())
        try:
            yield
        finally:
            sweeping.cancel()
            with suppress(asyncio.CancelledError):
                await sweeping
            if self._tasks:
                await asyncio.wait(self._tasks, timeout=5)
            if self._login_engine is not None:
                await self._login_engine.dispose()
