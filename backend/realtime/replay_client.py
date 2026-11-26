"""녹화본 재생 클라이언트 (backend/realtime/replay_client.py, 개발용 · 시청 호출 없음).

record_realtime.py의 loc.jsonl을 읽어, 시계(ScaledClock)의 시뮬레이션 시각 이전에 녹화된
그 노선의 최신 응답을 돌려준다. 녹화가 실패였으면 예외를 낸다.
- 녹화에 없는 노선이나 max_age_s보다 오래된 응답만 있는 노선은 빈 목록(운행 차량 없음)으로 본다.
"""
from __future__ import annotations

import bisect
import json
from datetime import datetime
from pathlib import Path

from .clock import KST, ScaledClock


class ReplayError(RuntimeError):
    pass


def load_loc(path: Path) -> dict[str, list[tuple[float, dict]]]:
    rows: dict[str, list[tuple[float, dict]]] = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            r = json.loads(line)
            ts = datetime.fromisoformat(r["ts"]).timestamp()
            rows.setdefault(r["route_id"], []).append((ts, r))
    for v in rows.values():
        v.sort(key=lambda x: x[0])
    return rows


def replay_start(rows: dict[str, list[tuple[float, dict]]], hhmmss: str | None) -> float:
    """재생 시작 시각(epoch). hhmmss가 없으면 녹화 시작, 있으면 녹화 첫날의 그 시각."""
    first = min(v[0][0] for v in rows.values() if v)
    if not hhmmss:
        return first
    parts = [int(x) for x in hhmmss.split(":")] + [0, 0]
    day = datetime.fromtimestamp(first, KST)
    return day.replace(hour=parts[0], minute=parts[1], second=parts[2], microsecond=0).timestamp()


class ReplayLocationClient:
    def __init__(self, rows: dict[str, list[tuple[float, dict]]], clock, max_age_s: float = 300.0) -> None:
        self.rows = rows
        self._ts = {rid: [t for t, _ in v] for rid, v in rows.items()}
        self.clock = clock
        self.max_age_s = max_age_s
        self.calls = 0

    @classmethod
    def from_file(cls, path: str | Path, speed: float = 1.0, start: str | None = None):
        rows = load_loc(Path(path))
        if not rows:
            raise ValueError(f"녹화가 비어 있음: {path}")
        clock = ScaledClock(replay_start(rows, start), speed)
        return cls(rows, clock)

    @property
    def span(self) -> tuple[float, float]:
        return (min(v[0][0] for v in self.rows.values()), max(v[-1][0] for v in self.rows.values()))

    async def fetch(self, route_id: str) -> list[dict]:
        self.calls += 1
        now = self.clock.now()
        ts = self._ts.get(route_id)
        if not ts:
            return []
        i = bisect.bisect_right(ts, now) - 1
        if i < 0 or now - ts[i] > self.max_age_s:
            return []
        r = self.rows[route_id][i][1]
        if "error" in r:
            raise ReplayError(r["error"])
        return [dict(v) for v in r.get("vehicles", [])]

    async def aclose(self) -> None:
        pass
