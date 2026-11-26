"""관리용 API (backend/api/admin_realtime.py, TASK 3.3.6·7장).

정식 인증 전 임시 보호: ASANBIS_ADMIN_TOKEN이 설정되지 않았으면 관리용 API 전체가 404,
X-Admin-Token 헤더가 다르면 401. 내부에서는 LocationHub의 함수를 부를 뿐이다.
"""
from __future__ import annotations

import hmac

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Request

router = APIRouter(prefix="/api/admin", tags=["admin"])


def require_admin(request: Request, x_admin_token: str | None = Header(default=None)) -> None:
    token = request.app.state.cfg.admin_token
    if not token:
        raise HTTPException(404, "Not Found")
    if not x_admin_token or not hmac.compare_digest(x_admin_token, token):
        raise HTTPException(401, "관리 토큰이 맞지 않는다")


def _hub(request: Request):
    return request.app.state.hub


@router.get("/realtime/settings", dependencies=[Depends(require_admin)])
async def get_settings(request: Request):
    return _hub(request).get_settings()


@router.patch("/realtime/settings", dependencies=[Depends(require_admin)])
async def patch_settings(request: Request, body: dict = Body(...)):
    try:
        return _hub(request).update_settings(**body)
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.put("/realtime/routes/{route_id}/interval", dependencies=[Depends(require_admin)])
async def put_route_interval(route_id: str, request: Request, body: dict = Body(...)):
    hub = _hub(request)
    if not hub.has_route(route_id):
        raise HTTPException(404, f"그래프에 없는 노선: {route_id}")
    if "seconds" not in body:
        raise HTTPException(422, '{"seconds": 초} 형식이어야 한다')
    try:
        return hub.set_route_interval(route_id, body["seconds"])
    except ValueError as e:
        raise HTTPException(422, str(e))


@router.post("/vehicles/reload", dependencies=[Depends(require_admin)])
async def reload_vehicles(request: Request):
    """차량 디렉터리·아이콘 폴더 다시 읽기. 새 디렉터리를 다 만든 뒤 한 번에 바꿔 끼운다."""
    from ..vehicles.loader import load_directory

    cfg = request.app.state.cfg
    hub = _hub(request)
    d = await load_directory(fleet_json=cfg.fleet_json, icon_dir=cfg.icon_dir, icon_base_url=cfg.icon_base_url,
                             livery_by_region=cfg.livery_by_region,
                             **({"db_reader": request.app.state.db_reader}
                                if getattr(request.app.state, "db_reader", None) else {}))
    hub.vehicles = d
    return d.stats()


@router.delete("/realtime/routes/{route_id}/interval", dependencies=[Depends(require_admin)])
async def delete_route_interval(route_id: str, request: Request):
    hub = _hub(request)
    if not hub.has_route(route_id):
        raise HTTPException(404, f"그래프에 없는 노선: {route_id}")
    return hub.set_route_interval(route_id, None)
