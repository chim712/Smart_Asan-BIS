"""Smart Asan BIS 백엔드 (backend/app.py).

    uvicorn backend.app:app --workers 1 --port 8000

**worker는 반드시 1개.** 캐시와 폴러가 프로세스 메모리에 있으므로 worker가 여럿이면 worker마다
폴러가 생겨 시청 호출이 그만큼 늘어난다.

기동(lifespan): 그래프 파일 읽기 → 노선 선형(locate.routes_from_city_graph) → LocationHub → 폴러 시작.
"""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from core.realtime.locate import routes_from_city_graph

from .api import admin_realtime as admin_api
from .api import admin_strand as strand_api
from .api import realtime as realtime_api
from core.config import bis_headers

from .realtime.client import AsanLocationClient
from .realtime.clock import SystemClock
from .realtime.hub import LocationHub
from .realtime.replay_client import ReplayLocationClient
from .settings import AppSettings
from .vehicles.loader import load_directory

log = logging.getLogger("asanbis")


def load_graph(path) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def route_meta(graph: dict) -> dict[str, dict]:
    return {r["route_id"]: {"name": r.get("route_name", "").strip(), "group": r.get("group_default", ""),
                            "route_type": r.get("route_type", "").strip()}
            for r in graph["routes"]}


def build_hub(cfg: AppSettings) -> LocationHub:
    graph = load_graph(cfg.graph_json)
    routes = routes_from_city_graph(graph)
    if cfg.rt_source == "replay":
        client = ReplayLocationClient.from_file(cfg.replay_loc, cfg.replay_speed, cfg.replay_start)
        clock = client.clock
        log.info("재생 모드: %s, %s배속 (시청 호출 없음)", cfg.replay_loc, cfg.replay_speed)
    else:
        client = AsanLocationClient(bis_headers(page="line", tool="realtime"), timeout=cfg.rt_timeout)
        clock = SystemClock()
    timetable: dict[str, list[dict]] = {r["route_id"]: [] for r in graph["routes"]}
    for row in graph.get("timetable", []):
        timetable.setdefault(row["route_id"], []).append(row)
    hub = LocationHub(routes, client, clock=clock, settings_file=cfg.settings_file,
                      route_meta=route_meta(graph), raw_log_dir=cfg.raw_log_dir, timetable=timetable)
    hub.graph = graph
    return hub


def create_app(cfg: AppSettings | None = None, hub: LocationHub | None = None,
               db_reader=None) -> FastAPI:
    """cfg·hub·db_reader를 주면 그대로 쓴다(시험용). 없으면 환경변수로 만든다."""
    c = cfg or AppSettings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        h = hub
        if h is None:
            c.validate()
            h = build_hub(c)
        app.state.cfg, app.state.hub, app.state.db_reader = c, h, db_reader
        if h.vehicles is None:
            h.vehicles = await load_directory(
                fleet_json=c.fleet_json, icon_dir=c.icon_dir, icon_base_url=c.icon_base_url,
                livery_by_region=c.livery_by_region, **({"db_reader": db_reader} if db_reader else {}))
            log.info("차량 디렉터리: %s", h.vehicles.stats())
        h.start()
        try:
            yield
        finally:
            await h.stop()
            await h.client.aclose()

    app = FastAPI(title="Smart Asan BIS", lifespan=lifespan)
    app.include_router(realtime_api.router)
    app.include_router(admin_api.router)
    app.include_router(strand_api.router)
    # 아이콘 PNG: 개발 중 FastAPI가 서빙(배포는 nginx가 같은 폴더를 서빙)
    if c.icon_base_url.startswith("/"):
        app.mount(c.icon_base_url, StaticFiles(directory=c.icon_dir, check_dir=False), name="bus-icons")
    return app


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
app = create_app()
