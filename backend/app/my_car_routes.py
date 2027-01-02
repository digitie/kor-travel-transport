"""내 차 API. 지도 데이터와 달리 Fuel·EV 로그인 세션을 직접 확인하고, 관리자 인증은 받지 않는다."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse
from fastapi.routing import APIRoute

from app.schemas import MyCarAuthorization, MyCarChange, MyCarConnected, MyCarDisconnected, MyCarFinish, MyCarState
from app.services.my_car import Caller, Client, MyCar

_NO_STORE = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"}


def build_my_car_router(service: MyCar) -> APIRouter:
    class UserRoute(APIRoute):
        """본문과 경로 값을 검사하기 전에 사용자부터 확인한다. 쓸 수 없는 계정에는 언제나 404만 보인다."""

        def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
            handle = super().get_route_handler()

            async def checked(request: Request) -> Response:
                try:
                    request.state.my_car = await service.caller(request)
                    response = await handle(request)
                except HTTPException as error:
                    error.headers = {**_NO_STORE, **(error.headers or {})}
                    raise
                except RequestValidationError:
                    # 공용 답은 받은 값(교환권)을 되돌려 적고 저장을 막지 않는다.
                    raise HTTPException(422, "요청을 읽을 수 없습니다.", headers=_NO_STORE) from None
                response.headers.update(_NO_STORE)
                return response

            return checked

    router = APIRouter(prefix="/my-car", tags=["my-car"])

    @router.get("/callback", status_code=303, response_class=RedirectResponse,
                summary="현대자동차 로그인에서 돌아오는 주소")
    async def callback(request: Request) -> RedirectResponse:
        query = request.query_params
        states, codes = query.getlist("state"), query.getlist("code")
        target = await service.callback(states[0] if len(states) == 1 else "", codes[0] if len(codes) == 1 else None)
        return RedirectResponse(target, status_code=303, headers=_NO_STORE)

    user = APIRouter(prefix="/{client}", route_class=UserRoute, responses={404: {"description": "쓸 수 없는 계정"}})

    def caller(request: Request) -> Caller:
        return request.state.my_car

    @user.get("", summary="내 차와 마지막 값. 10분이 지났으면 새로 읽는다")
    async def read(request: Request, client: Client) -> MyCarState:
        return await service.read(caller(request))

    @user.post("/connect", summary="현대자동차 로그인 주소를 만든다")
    async def connect(request: Request, client: Client) -> MyCarAuthorization:
        return MyCarAuthorization(authorize_url=await service.connect(caller(request)))

    @user.post("/finish", summary="돌아온 화면이 교환권을 내고 연결을 마친다")
    async def finish(request: Request, client: Client, body: MyCarFinish) -> MyCarConnected:
        return await service.finish(caller(request), body.code)

    @user.post("/refresh", summary="현대자동차에서 새로 읽는다. 1분에 한 번")
    async def refresh(request: Request, client: Client) -> MyCarState:
        return await service.read(caller(request), force=True)

    @user.patch("/cars/{car_id}", summary="대표 차와 기름 종류를 바꾼다")
    async def change(request: Request, client: Client, car_id: UUID, body: MyCarChange) -> MyCarState:
        return await service.change(caller(request), car_id, body.model_dump(exclude_unset=True))

    @user.delete("", summary="연결을 끊고 토큰과 차 정보를 지운다. 허용에서 빠진 계정도 남은 연결을 끊을 수 있다")
    async def disconnect(request: Request, client: Client) -> MyCarDisconnected:
        return MyCarDisconnected(revoked=await service.disconnect(caller(request).user_id))

    router.include_router(user)
    return router
