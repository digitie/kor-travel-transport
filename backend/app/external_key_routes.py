# SPDX-License-Identifier: GPL-3.0-or-later
"""로그인한 관리자의 외부 읽기 키 발급·변경·폐기와 사용량."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from kortravelcommon.callers import PUBLIC_READ
from kortravelcommon.external_keys import api, store
from sqlalchemy import text

from app.core.external_reads import TABLES, ExternalReads


def build_external_key_router(reads: ExternalReads, require_admin_token) -> APIRouter:
    async def require_owner(request: Request, response: Response) -> None:
        response.headers["Cache-Control"] = "private, no-store"
        require_admin_token(request)
        actor = request.headers.get("x-transport-admin-actor", "")
        if (not actor.strip() or not actor.isprintable() or any(len(request.headers.getlist(name)) != 1 for name in (
                "x-transport-admin-token", "x-transport-admin-roles", "x-transport-admin-actor"))
                or "admin" not in request.state.admin_roles or not request.state.actor.strip()
                or not request.state.actor.isprintable()):
            raise HTTPException(403, "관리자 권한이 필요합니다.")
        if reads.engine.dialect.name != "postgresql":
            raise HTTPException(503, "외부 키 저장소를 사용할 수 없습니다.")

    router = APIRouter(prefix="/admin/api-keys", dependencies=[Depends(require_owner)])

    @router.get("")
    async def listing() -> list[api.PublicApiKeyItem]:
        async with reads.engine.connect() as conn:
            return [api.key_item(row) for row in await store.list_public_api_keys(conn, TABLES)]

    @router.get("/{key_id}/usage")
    async def usage(key_id: UUID) -> list[api.PublicApiKeyUsageItem]:
        since = datetime.now(store.KST).date() - timedelta(days=29)
        async with reads.engine.connect() as conn:
            return api.usage_items(await store.public_api_key_usage(conn, TABLES, since=since, key_id=str(key_id)))

    async def write(request: Request, action: str, mutate):
        # 지문·원문은 감사 기록에 넣지 않는다. 변경과 감사가 함께 확정된 뒤에만 인메모리 목록을 연다.
        async with reads.writing:
            try:
                async with reads.engine.begin() as conn:
                    item, result = await mutate(conn)
                    await conn.execute(text(
                        "INSERT INTO transport_keys.audit (key_id, action, actor) VALUES (:id, :action, :actor)"
                    ), {"id": UUID(item.id), "action": action, "actor": request.state.actor})
                    reads.blocked = True
            except store.PublicApiKeyNotEditable:
                raise HTTPException(409, "바꿀 수 없는 키입니다.") from None
            except ValueError:
                raise HTTPException(422, "기간·한도·허용 사이트를 확인해 주세요.") from None
            reads.blocked = not await reads.keys.refresh()
            return result

    @router.post("", status_code=201)
    async def issue(request: Request, body: api.PublicApiKeyIssue) -> api.PublicApiKeyIssued:
        if body.scopes != [PUBLIC_READ]:
            raise HTTPException(422, "외부 읽기 권한만 발급할 수 있습니다.")

        async def mutate(conn):
            issued = await store.issue_public_api_key(conn, TABLES, created_by=request.state.actor, **body.model_dump())
            result = api.issued_item(issued)
            return result.item, result

        return await write(request, "issue", mutate)

    @router.patch("/{key_id}")
    async def change(request: Request, key_id: UUID, body: api.PublicApiKeyUpdate) -> api.PublicApiKeyItem:
        async def mutate(conn):
            changed = await store.update_public_api_key(conn, TABLES, str(key_id), body.changes)
            if changed is None:
                raise HTTPException(404, "키를 찾을 수 없습니다.")
            return changed.after, api.key_item(changed.after)

        return await write(request, "change", mutate)

    @router.delete("/{key_id}")
    async def revoke(request: Request, key_id: UUID) -> api.PublicApiKeyItem:
        async def mutate(conn):
            record = await store.revoke_public_api_key(conn, TABLES, str(key_id), revoked_by=request.state.actor)
            if record is None:
                raise HTTPException(404, "사용 중인 키를 찾을 수 없습니다.")
            return record, api.key_item(record)

        return await write(request, "revoke", mutate)

    return router
