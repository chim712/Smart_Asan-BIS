"""실시간 위치 조회·SSE·상태 라우터 (backend/api/realtime.py, TASK 7장).

모든 시청 호출은 LocationHub의 폴러가 한다. 여기서는 hub에 묻기만 한다.
"""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/api/realtime", tags=["realtime"])
KEEPALIVE_S = 20.0   # 실제 초


def _hub(request: Request):
    return request.app.state.hub


def _ids(hub, text: str | None) -> list[str]:
    ids = [x.strip() for x in (text or "").split(",") if x.strip()]
    unknown = [r for r in ids if not hub.has_route(r)]
    if unknown:
        raise HTTPException(404, f"그래프에 없는 노선: {', '.join(unknown)}")
    return list(dict.fromkeys(ids))


@router.get("/routes/{route_id}")
async def get_route(route_id: str, request: Request):
    hub = _hub(request)
    if not hub.has_route(route_id):
        raise HTTPException(404, f"그래프에 없는 노선: {route_id}")
    return await hub.get_route(route_id)


@router.get("/routes")
async def get_routes(request: Request, ids: str = Query(..., description="route_id 쉼표 구분")):
    hub = _hub(request)
    rids = _ids(hub, ids)
    if not rids:
        raise HTTPException(422, "ids가 비었다")
    return await hub.get_routes(rids)


@router.get("/groups/{group_code}")
async def get_group(group_code: str, request: Request):
    hub = _hub(request)
    rids = hub.group_routes(group_code)
    if not rids:
        raise HTTPException(404, f"노선이 없는 계열: {group_code}")
    out = await hub.get_routes(rids)
    out["group"] = group_code
    return out


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"


@router.get("/stream")
async def stream(request: Request, routes: str | None = None, group: str | None = None):
    hub = _hub(request)
    rids = _ids(hub, routes) if routes else hub.group_routes(group or "")
    if not rids:
        raise HTTPException(404, "구독할 노선이 없다(routes 또는 group)")

    async def gen():
        q = hub.subscribe(rids)
        try:
            for rid in rids:                       # 연결 즉시 현재 캐시
                yield _sse("route", hub.snapshot(rid))
            while True:
                if await request.is_disconnected():
                    break
                try:
                    rid = await asyncio.wait_for(q.get(), KEEPALIVE_S)
                except asyncio.TimeoutError:
                    # 주석 줄 대신 이벤트로 보내 클라이언트가 끊김을 감지할 수 있게 한다(주석은 JS에 안 보임)
                    yield "event: ping\ndata: {}\n\n"
                    continue
                yield _sse("route", hub.snapshot(rid))
        finally:
            hub.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/status")
async def status(request: Request):
    return _hub(request).status()
