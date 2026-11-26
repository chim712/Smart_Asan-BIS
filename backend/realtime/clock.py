"""시계 (backend/realtime/clock.py).

LocationHub는 시각을 이 객체로만 얻고 기다린다. 실서비스는 SystemClock, 녹화 재생과 시험은
ScaledClock(시뮬레이션 시각 = 시작 시각 + 경과 실시간 × 배속)을 쓴다. 설정값(초)은 모두
시뮬레이션 초이며, 실제로 기다릴 때만 to_real()로 바꾼다.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))  # Windows에 tzdata가 없을 수 있어 zoneinfo 대신 고정 오프셋


def iso_kst(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, KST).isoformat(timespec="milliseconds")


class SystemClock:
    speed = 1.0

    def now(self) -> float:
        return time.time()

    def to_real(self, dt: float) -> float:
        return max(0.0, dt)

    async def sleep(self, dt: float) -> None:
        await asyncio.sleep(max(0.0, dt))


class ScaledClock(SystemClock):
    """start(epoch 초)부터 speed배로 흐르는 시계."""

    def __init__(self, start: float | None = None, speed: float = 1.0) -> None:
        if speed <= 0:
            raise ValueError("speed는 0보다 커야 한다")
        self.speed = float(speed)
        self.start = time.time() if start is None else float(start)
        self._m0 = time.perf_counter()   # Windows의 monotonic은 해상도가 약 15ms라 배속하면 거칠다

    def now(self) -> float:
        return self.start + (time.perf_counter() - self._m0) * self.speed

    def to_real(self, dt: float) -> float:
        return max(0.0, dt) / self.speed

    async def sleep(self, dt: float) -> None:
        await asyncio.sleep(self.to_real(dt))
