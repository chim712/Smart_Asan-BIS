"""실시간 위치 캐시·폴러 (backend/realtime/hub.py, TASK 3.1~3.7).

구조
- 노선(route_id)마다 RouteState(캐시·활성 여부·다음 예정 시각)를 둔다.
- 시청 호출은 폴러 하나(asyncio 태스크 1개)만 한다. 동시 호출은 항상 1개, 연속 호출 사이는 min_gap_s 이상.
  요청 처리 코드는 시청을 부르지 않고 "첫 요청 대기열"에 노선을 넣은 뒤 결과를 기다린다.
- 같은 노선의 요청은 그 노선의 다음 호출 결과(future 하나)를 같이 기다린다(single-flight).
  기다림 상한(wait_max_s)이 지나면 있는 캐시를 stale로, 없으면 pending으로 돌려준다. 호출은 취소하지 않는다.
- Tracker는 스레드 안전하지 않다. update/expire는 이 이벤트 루프(폴러) 안에서만 부른다.
- uvicorn은 worker 1개로 띄운다. worker가 여럿이면 캐시·폴러가 worker마다 생겨 시청 호출이 늘어난다.

시각은 모두 clock.now()(epoch 초, 재생 때는 시뮬레이션 시각)이고 설정값도 그 기준 초다.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from core.realtime.locate import Position, RouteLine, Tracker

from . import schedule, serialize
from .clock import KST, SystemClock, iso_kst
from . import config as rtconfig
from .config import RealtimeSettings

log = logging.getLogger("asanbis.realtime")

FIRST, REGULAR, OFFHOURS_CHECK = schedule.FIRST, schedule.REGULAR, "offhours_check"


@dataclass
class RouteState:
    route_id: str
    name: str = ""
    group: str = ""
    active: bool = False
    subscribers: int = 0
    last_touch: float = -math.inf          # 마지막 요청 또는 구독 해제 시각
    recent_requests: int = 0               # 우선순위 동점 처리용(호출마다 0으로)
    queued_first: bool = False
    calling: bool = False
    next_due: float | None = None
    interval: float | None = None          # 마지막으로 적용한 간격
    base_interval: float | None = None     # 실패 전 정상 간격(백오프 기준)
    fetched_at: float | None = None        # 마지막 성공 시각
    last_call_end: float | None = None
    last_call_kind: str | None = None
    error_count: int = 0                   # 연속 실패 수
    last_error: str | None = None
    positions: list[Position] = field(default_factory=list)
    waiter: asyncio.Future | None = None
    version: int = 0
    call_ends: deque = field(default_factory=lambda: deque(maxlen=64))   # (end, n_vehicles, kind)


class LocationHub:
    def __init__(self, routes: dict[str, RouteLine], client, *, settings: RealtimeSettings | None = None,
                 clock=None, route_meta: dict[str, dict] | None = None, describe=None,
                 raw_log_dir: Path | None = None, timetable: dict[str, list[dict]] | None = None,
                 settings_file: Path | None = None) -> None:
        self.routes = routes
        self.client = client
        self.settings_file = Path(settings_file) if settings_file else None
        # settings를 주지 않으면 저장 파일 > 환경변수 > 기본값으로 읽는다
        self.settings = settings or rtconfig.load_settings(self.settings_file)
        self.clock = clock or SystemClock()
        self.tracker = Tracker(routes)
        self.describe = describe
        self.vehicles = None    # VehicleDirectory. 재적재 때 통째로 바꿔 끼운다(set_vehicles)
        self.raw_log_dir = Path(raw_log_dir) if raw_log_dir else None
        meta = route_meta or {}
        self.states: dict[str, RouteState] = {
            rid: RouteState(rid, meta.get(rid, {}).get("name", line.name), meta.get(rid, {}).get("group", ""))
            for rid, line in routes.items()}
        # 운행 구간(3.3.4). timetable이 None이면 전 노선 "unknown"(제외하지 않음)
        self.timetable = timetable
        self.lengths = {rid: line.length for rid, line in routes.items()}
        self.windows: dict[str, list | None] = {}
        self._windows_key = None
        self.offhours_vehicle_seen = 0        # 운행 구간 밖 확인에서 차량이 나온 횟수
        self._first: deque[str] = deque()
        self._recent_kinds: deque[str] = deque(maxlen=20)
        self._history: deque[tuple] = deque()   # (end, route_id, kind, ok, n_vehicles, ms)
        self._subs: set[asyncio.Queue] = set()
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._last_call_end = -math.inf
        self.in_flight = 0
        self.max_in_flight = 0
        self.calls_total = 0

    # ------------------------------------------------------------------ 수명
    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.get_running_loop().create_task(self._run(), name="asanbis-poller")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    # ------------------------------------------------------------------ 설정 (3.3.6)
    def get_settings(self) -> dict:
        return self.settings.as_dict()

    def update_settings(self, **changes) -> dict:
        """일부 설정을 바꾸고 바뀐 뒤 전체 설정을 돌려준다. 틀리면 ValueError(아무것도 안 바뀜).
        진행 중인 호출과 이미 잡힌 next_due는 그대로 두고, 간격이 줄어든 경우에만 next_due를 앞당긴다."""
        new = rtconfig.apply_changes(self.settings, changes)
        changed = rtconfig.diff(self.settings, new)
        if not changed:
            return self.get_settings()
        if self.settings_file is not None:
            rtconfig.save_changes(self.settings_file, new, list(changed))   # 저장에 실패하면 바꾸지 않는다
        for k, (a, b) in changed.items():
            log.info("설정 변경 %s: %r → %r", k, a, b)
        self.settings = new
        self._reschedule(self.clock.now())
        self._wake.set()
        return self.get_settings()

    def set_route_interval(self, route_id: str, seconds: float | None) -> dict:
        """노선별 갱신 간격 덮어쓰기. None이면 해제."""
        if route_id not in self.states:
            raise KeyError(route_id)
        ov = dict(self.settings.route_interval_override_s)
        if seconds is None:
            ov.pop(route_id, None)
        else:
            ov[route_id] = seconds
        return self.update_settings(route_interval_override_s=ov)

    def _reschedule(self, now: float) -> None:
        for st in self.states.values():
            if not st.active or st.calling or st.next_due is None or st.last_call_end is None:
                continue
            if st.error_count:            # 백오프 중인 노선은 그대로
                continue
            iv = self.interval_for(st, len(st.positions))
            due = st.last_call_end + iv
            if due < st.next_due:          # 늘어난 간격은 다음 호출 뒤부터 적용
                st.next_due = due
                st.interval = st.base_interval = iv

    # ------------------------------------------------------------------ 조회 (요청 처리 쪽)
    def has_route(self, route_id: str) -> bool:
        return route_id in self.states

    def group_routes(self, group: str) -> list[str]:
        return sorted(r for r, st in self.states.items() if st.group == group)

    async def get_route(self, route_id: str) -> dict:
        """노선 하나(3.6). 그래프에 없는 노선은 KeyError."""
        st = self.states[route_id]
        now = self.clock.now()
        st.last_touch = now
        st.recent_requests += 1
        if self._offhours(st, now):
            self._touch_offhours(st, now)
            return self._snapshot(st, now)
        if self._fresh_on_touch(st, now):
            return self._snapshot(st, now)
        if st.active and st.error_count and not st.calling and st.fetched_at is not None:
            return self._snapshot(st, now)   # 실패 뒤 늦춘 갱신을 기다리지 않고 이전 캐시를 stale로
        fut = self._want(st, now)
        timed_out = False
        try:
            await asyncio.wait_for(asyncio.shield(fut), self.clock.to_real(self.settings.wait_max_s))
        except asyncio.TimeoutError:
            timed_out = True
        return self._snapshot(st, self.clock.now(), timed_out=timed_out)

    async def get_routes(self, route_ids: list[str]) -> dict:
        """여러 노선. 모두 같은 상한까지만 기다리고, 아직 못 받은 노선은 pending_routes."""
        res = await asyncio.gather(*(self.get_route(r) for r in route_ids))
        return {"routes": [r for r in res if not r["pending"]],
                "pending_routes": [r["route_id"] for r in res if r["pending"]]}

    def snapshot(self, route_id: str) -> dict:
        return self._snapshot(self.states[route_id], self.clock.now())

    # -- SSE 구독
    def subscribe(self, route_ids: list[str]) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        q.route_ids = set(route_ids)  # type: ignore[attr-defined]
        self._subs.add(q)
        now = self.clock.now()
        for rid in route_ids:
            st = self.states[rid]
            st.subscribers += 1
            st.last_touch = now
            if self._offhours(st, now):
                self._touch_offhours(st, now)
            elif not self._fresh_on_touch(st, now):
                self._want(st, now)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        if q not in self._subs:
            return
        self._subs.discard(q)
        now = self.clock.now()
        for rid in q.route_ids:  # type: ignore[attr-defined]
            st = self.states[rid]
            st.subscribers = max(0, st.subscribers - 1)
            st.last_touch = now   # 끊긴 뒤 idle_timeout_s가 지나면 비활성

    # ------------------------------------------------------------------ 상태 판정
    def _ensure_windows(self, now: float) -> None:
        """운행 구간은 하루 한 번(날짜가 바뀔 때, 관련 설정이 바뀔 때) 계산해 둔다."""
        if self.timetable is None:
            return
        s = self.settings
        d = datetime.fromtimestamp(now, KST).date()
        key = (d, s.offhours_lead_min, s.offhours_speed_kmh, s.offhours_margin_min)
        if key != self._windows_key:
            self.windows = schedule.build_windows(
                self.timetable, self.lengths, d, lead_min=s.offhours_lead_min,
                speed_kmh=s.offhours_speed_kmh, margin_min=s.offhours_margin_min)
            self._windows_key = key

    def _windows_of(self, st: RouteState, now: float) -> list | None:
        if not self.settings.offhours_enabled or self.timetable is None:
            return None
        self._ensure_windows(now)
        return self.windows.get(st.route_id)

    def _offhours(self, st: RouteState, now: float) -> bool:
        """운행 시간 밖이면 True(정기 호출 대상 아님). 구간이 끝났어도 마지막 응답에 차량이 있으면
        0대가 될 때까지는 운행 중으로 본다(늦게 끝나는 차를 갑자기 지우지 않음)."""
        w = self._windows_of(st, now)
        if w is None or schedule.in_window(w, now):
            return False
        return not (st.positions and st.error_count == 0)

    def _service(self, st: RouteState, now: float) -> tuple[str, float | None]:
        w = self._windows_of(st, now)
        if w is None:
            return "unknown", None
        if self._offhours(st, now):
            return "offhours", schedule.next_start(w, now)
        return "in_service", None

    def _touch_offhours(self, st: RouteState, now: float) -> None:
        """운행 시간 밖 노선의 요청·구독: 부르지 않고 활성만 유지한다(구간이 시작되면 폴러가 부름)."""
        if not st.active:
            st.active = True
            st.next_due = now
            self._wake.set()

    def _fresh_on_touch(self, st: RouteState, now: float) -> bool:
        """요청·구독이 들어왔을 때 캐시로 바로 답할 수 있는지. 비활성 노선이면 활성으로 바꾼다."""
        s = self.settings
        if st.fetched_at is None:
            return False
        age = now - st.fetched_at
        if st.active:
            return st.error_count == 0 and age <= (st.interval or s.interval_s)
        if age <= s.interval_s and st.error_count == 0:
            st.active = True     # 캐시가 15초 안: 캐시로 답하고 활성으로(다음 갱신은 마지막 호출 + 간격)
            st.interval = st.base_interval = st.interval or s.interval_s
            st.next_due = (st.last_call_end or now) + st.interval
            self._wake.set()
            return True
        return False

    def _want(self, st: RouteState, now: float) -> asyncio.Future:
        """이 노선의 다음 호출 결과를 기다릴 future. 비활성이면 첫 요청 대기열에 넣는다."""
        if st.waiter is None or st.waiter.done():
            st.waiter = asyncio.get_running_loop().create_future()
        if not st.active:
            st.active = True
            st.next_due = None
            if not st.queued_first:
                st.queued_first = True
                self._first.append(st.route_id)
            self._wake.set()
        return st.waiter

    def _snapshot(self, st: RouteState, now: float, timed_out: bool = False) -> dict:
        service, next_at = self._service(st, now)
        pending = st.fetched_at is None and service != "offhours"
        if service == "offhours":
            vehicles = []   # 운행이 끝났으므로 이전 캐시가 있어도 내보내지 않는다
        else:
            line = self.routes.get(st.route_id)
            vd = self.vehicles
            describe = vd.describe if vd is not None else self.describe
            vehicles = [serialize.position_dict(p, line, describe) for p in st.positions]
        stale = (st.fetched_at is not None and (st.error_count > 0 or timed_out)) and service != "offhours"
        return serialize.route_dict(
            route_id=st.route_id, route_name=st.name, fetched_at=st.fetched_at, now=now,
            stale=bool(stale), pending=pending, last_error=st.last_error, error_count=st.error_count,
            service=service, next_service_at=next_at, vehicles=vehicles)

    # ------------------------------------------------------------------ 폴러
    async def _run(self) -> None:
        while True:
            try:
                await self._wait_gap()
                self._wake.clear()
                now = self.clock.now()
                self._sweep(now)
                pick = self._pick(now)
                if pick is None:
                    await self._idle_wait(now)
                    continue
                await self._call(*pick)
            except asyncio.CancelledError:
                raise
            except Exception:                      # 폴러 전체가 멈추지 않게
                log.exception("폴러 루프 오류")
                await self.clock.sleep(1.0)

    async def _wait_gap(self) -> None:
        while True:
            gap = self._last_call_end + self.settings.min_gap_s - self.clock.now()
            if gap <= 0:
                return
            await self.clock.sleep(gap)

    async def _idle_wait(self, now: float) -> None:
        dues = [st.next_due for st in self.states.values() if st.active and st.next_due is not None]
        timeout = min(dues) - now if dues else 5.0
        timeout = min(max(timeout, 0.0), 5.0)      # 비활성 전환·날짜 바뀜 확인을 위해 길게 자지 않는다
        try:
            await asyncio.wait_for(self._wake.wait(), self.clock.to_real(timeout) + 0.001)
        except asyncio.TimeoutError:
            pass

    def _sweep(self, now: float) -> None:
        """요청·구독 없이 idle_timeout_s가 지난 노선을 비활성으로 바꾼다(캐시는 남김)."""
        idle = self.settings.idle_timeout_s
        for st in self.states.values():
            if st.active and st.subscribers == 0 and not st.calling and now - st.last_touch > idle:
                st.active = False
                st.next_due = None
                self._drop_first(st)
                self._resolve(st)

    def _pick(self, now: float) -> tuple[str, str] | None:
        """다음에 부를 노선(3.3.2). 운행 시간 밖 노선은 후보에서 뺀다."""
        sets = self.settings
        first = []
        for rid in list(self._first):
            st = self.states[rid]
            if not st.active:
                self._drop_first(st)
            elif self._offhours(st, now):
                self._drop_first(st)
                st.next_due = now
                self._resolve(st)
            else:
                first.append(rid)
        due = []
        for st in self.states.values():
            if not st.active or st.queued_first or st.next_due is None or st.next_due > now:
                continue
            if self._offhours(st, now):
                if sets.offhours_interval_s > 0:      # 안전장치: 드물게 확인
                    nxt = (st.last_call_end if st.last_call_end is not None else -math.inf) \
                        + sets.offhours_interval_s
                    if nxt > now:
                        st.next_due = nxt
                        continue
                else:                                  # 구간이 시작되는 시각에 즉시 1회
                    st.next_due = schedule.next_start(self._windows_of(st, now) or [], now) \
                        or self._next_midnight(now)    # 오늘 구간이 없으면 자정에 다시 판단
                    continue
            due.append((st.next_due, st.subscribers + st.recent_requests, st.route_id))
        pick = schedule.pick_next(first, due, self._recent_kinds, sets.first_request_share)
        if pick is None:
            return None
        rid, kind = pick
        st = self.states[rid]
        if kind == FIRST:
            self._drop_first(st)
        elif self._offhours(st, now):
            kind = OFFHOURS_CHECK
        return rid, kind

    @staticmethod
    def _next_midnight(now: float) -> float:
        d = datetime.fromtimestamp(now, KST).date()
        return datetime(d.year, d.month, d.day, tzinfo=KST).timestamp() + 86400

    def _drop_first(self, st: RouteState) -> None:
        if st.queued_first:
            st.queued_first = False
            try:
                self._first.remove(st.route_id)
            except ValueError:
                pass

    async def _call(self, rid: str, kind: str) -> None:
        st = self.states[rid]
        st.calling = True
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        self.calls_total += 1
        t0 = time.perf_counter()
        ok, err, vehicles = True, None, []
        try:
            vehicles = await self.client.fetch(rid)
        except asyncio.CancelledError:
            raise
        except Exception as e:                     # 타임아웃·연결·HTTP·JSON 오류
            ok, err = False, f"{type(e).__name__}: {e}"[:300]
        finally:
            self.in_flight -= 1
            st.calling = False
        ms = int((time.perf_counter() - t0) * 1000)
        end = self.clock.now()
        self._last_call_end = end
        st.last_call_end, st.last_call_kind = end, kind
        st.recent_requests = 0
        if ok:
            st.positions = self.tracker.update(rid, vehicles, end)   # 최신 응답에 든 차량만
            self.tracker.expire(end)
            st.fetched_at = end
            st.error_count, st.last_error = 0, None
        else:
            st.error_count += 1
            st.last_error = err
            log.warning("위치 호출 실패 %s (%s) %d회 연속: %s", st.name, rid, st.error_count, err)
        st.call_ends.append((end, len(vehicles) if ok else None, kind))
        self._recent_kinds.append(FIRST if kind == FIRST else REGULAR)
        if kind == OFFHOURS_CHECK and ok and vehicles:
            self.offhours_vehicle_seen += 1
            log.warning("운행 구간 밖인데 차량 %d대: %s (%s) — 시간표 확인 필요", len(vehicles), st.name, rid)
        self._history.append((end, rid, kind, ok, len(vehicles) if ok else None, ms))
        self._trim_history(end)
        self._schedule_after(st, ok, len(vehicles), end)
        st.version += 1
        if self.settings.log_raw:
            self._log_raw(end, rid, ms, vehicles if ok else None, err)
        self._resolve(st)
        self._notify(rid)

    def interval_for(self, st: RouteState, n_vehicles: int) -> float:
        """정상(성공) 간격(3.3.3): 노선별 덮어쓰기 > 차량 있음 interval_s > 빈 노선 empty_interval_s."""
        s = self.settings
        ov = s.route_interval_override_s.get(st.route_id)
        if ov is not None:
            return float(ov)
        return s.interval_s if n_vehicles > 0 else s.empty_interval_s

    def _schedule_after(self, st: RouteState, ok: bool, n_vehicles: int, end: float) -> None:
        """호출 뒤 다음 예정 시각. 실패하면 직전 간격 × 2(최대 backoff_max_s, 직전보다 줄이지는 않음),
        성공하면 정상 간격으로 되돌린다. 운행 시간 밖이면 _pick이 다시 잡는다."""
        s = self.settings
        if ok:
            st.base_interval = self.interval_for(st, n_vehicles)
            st.interval = st.base_interval
        else:
            prev = st.interval or self.interval_for(st, len(st.positions))
            st.interval = max(prev, min(prev * 2, s.backoff_max_s))
        st.next_due = end + st.interval if st.active else None

    def _resolve(self, st: RouteState) -> None:
        if st.waiter is not None and not st.waiter.done():
            st.waiter.set_result(None)
        st.waiter = None

    def _notify(self, rid: str) -> None:
        for q in list(self._subs):
            if rid in q.route_ids:  # type: ignore[attr-defined]
                q.put_nowait(rid)

    def _trim_history(self, now: float) -> None:
        while self._history and now - self._history[0][0] > 3600:
            self._history.popleft()

    # ------------------------------------------------------------------ 원본 기록 (3.7)
    def _log_raw(self, ts: float, rid: str, ms: int, vehicles: list[dict] | None, err: str | None) -> None:
        base = self.raw_log_dir
        if base is None:
            return
        try:
            day = datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d")
            path = base / day / "loc.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            rec = {"ts": iso_kst(ts), "route_id": rid}
            if err is None:
                rec.update(ms=ms, vehicles=vehicles)
            else:
                rec["error"] = err
            with open(path, "a", encoding="utf-8") as f:   # 줄 단위 append, 닫을 때 flush
                f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
        except OSError:
            log.exception("원본 기록 실패")

    # ------------------------------------------------------------------ 상태 (7장)
    def status(self) -> dict:
        now = self.clock.now()
        self._trim_history(now)
        h = self._history
        routes, n_veh, n_empty, n_off = [], 0, 0, 0
        for st in self.states.values():
            if not (st.active or st.last_call_end is not None):
                continue
            service, _ = self._service(st, now)
            if st.active:
                if service == "offhours":
                    n_off += 1
                elif st.positions:
                    n_veh += 1
                else:
                    n_empty += 1
            routes.append({
                "route_id": st.route_id, "route_name": st.name, "active": st.active,
                "subscribers": st.subscribers, "vehicles": len(st.positions),
                "last_call_at": iso_kst(st.last_call_end), "next_due_at": iso_kst(st.next_due),
                "service": service, "interval_s": st.interval, "error_count": st.error_count, "last_error": st.last_error,
            })
        routes.sort(key=lambda r: (not r["active"], r["route_name"], r["route_id"]))
        return {
            "now": iso_kst(now),
            "settings": self.settings.as_dict(),
            "active_routes": {"with_vehicles": n_veh, "empty": n_empty, "offhours": n_off},
            # 처리량 한계(3.3.5): 15초는 목표이며 노선이 몰리면 고르게 늘어난다
            "throughput": {"max_calls_per_s": round(1 / self.settings.min_gap_s, 2),
                           "routes_per_interval": int(self.settings.interval_s / self.settings.min_gap_s)},
            "offhours": {"enabled": self.settings.offhours_enabled and self.timetable is not None,
                         "excluded_active_routes": n_off,
                         "vehicle_seen_outside_window": self.offhours_vehicle_seen},
            "calls": {"last_1min": sum(1 for x in h if now - x[0] <= 60),
                      "last_1h": len(h), "total": self.calls_total,
                      "errors_1h": sum(1 for x in h if not x[3])},
            "actual_interval_s": self._actual_interval(now),
            "first_queue": len(self._first),
            "vehicle_source": self.vehicles.source if self.vehicles is not None else "none",
            "routes": routes,
        }

    def _actual_interval(self, now: float) -> dict:
        """최근 5분 동안 차량 있는 활성 노선의 연속 호출 간격(중앙값·최대)."""
        gaps = []
        for st in self.states.values():
            ends = [e for e, n, _ in st.call_ends if now - e <= 300]
            ns = [n for e, n, _ in st.call_ends if now - e <= 300]
            for (a, b, nb) in zip(ends, ends[1:], ns[1:]):
                if nb:
                    gaps.append(b - a)
        if not gaps:
            return {"median": None, "max": None, "samples": 0}
        gaps.sort()
        return {"median": round(gaps[len(gaps) // 2], 1), "max": round(gaps[-1], 1), "samples": len(gaps)}
