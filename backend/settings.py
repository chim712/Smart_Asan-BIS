"""기동 설정 (backend/settings.py, TASK 5.1). 환경변수 → AppSettings. 실행 중에는 바뀌지 않는다.

core.config를 먼저 가져와 .env를 읽게 한다(이미 있는 환경변수가 우선).
상대 경로는 프로젝트 루트 기준이다.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from core.config import DATA_DIR, ROOT, bis_headers


def _path(value: str | None) -> Path | None:
    if not value:
        return None
    p = Path(value)
    return p if p.is_absolute() else ROOT / p


def _livery(value: str) -> dict[str, str]:
    out = {}
    for part in value.split(","):
        if ":" in part:
            k, v = part.split(":", 1)
            if k.strip() and v.strip():
                out[k.strip()] = v.strip()
    return out


@dataclass
class AppSettings:
    graph_json: Path | None = None
    rt_source: str = "live"                  # live | replay
    replay_loc: Path | None = None
    replay_speed: float = 1.0
    replay_start: str | None = None          # HH:MM[:SS]
    rt_timeout: float = 10.0
    settings_file: Path = DATA_DIR / "realtime" / "settings.json"
    raw_log_dir: Path = DATA_DIR / "realtime" / "live"
    admin_token: str | None = None
    icon_dir: Path = ROOT / "frontend" / "public" / "icons" / "bus"
    icon_base_url: str = "/static/icons/bus"
    livery_by_region: dict[str, str] = field(default_factory=lambda: {"asan": "asan", "cheonan": "cheonan"})
    fleet_json: Path | None = None

    @classmethod
    def from_env(cls, env=None) -> "AppSettings":
        e = os.environ if env is None else env
        s = cls()
        s.graph_json = _path(e.get("ASANBIS_GRAPH_JSON"))
        s.rt_source = e.get("ASANBIS_RT_SOURCE", "live").strip().lower()
        s.replay_loc = _path(e.get("ASANBIS_RT_REPLAY_LOC"))
        s.replay_speed = float(e.get("ASANBIS_RT_REPLAY_SPEED", "1"))
        s.replay_start = e.get("ASANBIS_RT_REPLAY_START") or None
        s.rt_timeout = float(e.get("ASANBIS_RT_TIMEOUT", "10"))
        s.settings_file = _path(e.get("ASANBIS_RT_SETTINGS_FILE")) or s.settings_file
        s.raw_log_dir = _path(e.get("ASANBIS_RT_RAW_DIR")) or s.raw_log_dir
        s.admin_token = e.get("ASANBIS_ADMIN_TOKEN") or None
        s.icon_dir = _path(e.get("ASANBIS_ICON_DIR")) or s.icon_dir
        s.icon_base_url = (e.get("ASANBIS_ICON_BASE_URL") or s.icon_base_url).rstrip("/")
        if e.get("ASANBIS_LIVERY_BY_REGION"):
            s.livery_by_region = _livery(e["ASANBIS_LIVERY_BY_REGION"])
        s.fleet_json = _path(e.get("ASANBIS_FLEET_JSON"))
        return s

    def validate(self) -> None:
        if self.graph_json is None:
            raise RuntimeError("ASANBIS_GRAPH_JSON(그래프 파일 경로)이 필요하다")
        if not self.graph_json.exists():
            raise RuntimeError(f"그래프 파일이 없다: {self.graph_json}")
        if self.rt_source not in ("live", "replay"):
            raise RuntimeError(f"ASANBIS_RT_SOURCE는 live 또는 replay: {self.rt_source}")
        if self.rt_source == "replay" and not (self.replay_loc and self.replay_loc.exists()):
            raise RuntimeError(f"재생 모드에는 ASANBIS_RT_REPLAY_LOC(loc.jsonl)가 필요하다: {self.replay_loc}")
        try:
            bis_headers()          # 헤더 값에 ASCII가 아닌 문자가 있으면 기동을 멈춘다(3.8)
        except ValueError as e:
            raise RuntimeError(str(e)) from e
