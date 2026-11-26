"""backend 실시간 위치 캐시·폴러 시험 (TASK_realtime_cache 8장).

    python -m unittest tests.test_location_hub -v      # 프로젝트 루트에서

**시청 서버를 호출하지 않는다.** 가짜 클라이언트가 호출 시각·동시 호출 수를 기록한다.
설정값은 허용 범위 안의 실제 값(초)을 쓰고, 시계(ScaledClock)를 빠르게 돌려 시험 시간을 줄인다.
Windows의 타이머 해상도(약 15ms)를 고려해 시각 비교에는 여유를 둔다.
녹화본 시험은 data/realtime/2026-11-20/loc.jsonl과 그래프가 있을 때만 돈다
(ASANBIS_REPLAY_LOC, ASANBIS_GRAPH로 바꿀 수 있음).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
import unittest
from datetime import date, datetime
from pathlib import Path

from backend.realtime import schedule as S
from backend.realtime.clock import KST, ScaledClock
from backend.realtime.config import RealtimeSettings
from backend.realtime.hub import LocationHub
from backend.realtime.replay_client import ReplayLocationClient, load_loc
from core.config import ROOT
from core.realtime import locate as L

T0 = datetime(2026, 11, 20, 15, 0, tzinfo=KST).timestamp()   # 목요일 15:00
SPEED = 10.0                     # Windows 타이머 해상도(약 15ms) × 배속 = 시뮬레이션 오차
LAT, LNG = 36.78, 127.0
SEG_ID = 6784139019272833712                                  # 2^53보다 큰 구간 ID

REPLAY_LOC = Path(os.getenv("ASANBIS_REPLAY_LOC", ROOT / "data/realtime/2026-11-20/loc.jsonl"))
GRAPH = Path(os.getenv("ASANBIS_GRAPH", ROOT / "data/snapshots/20261117/city_graph.json"))
logging.getLogger("asanbis").setLevel(logging.CRITICAL)          # 의도한 실패 로그를 숨긴다


def ll(s: float) -> tuple[float, float]:
    return LAT, LNG + s / L.KX


def make_line(rid: str, length: int = 3000, gap: int = 500) -> L.RouteLine:
    pts = [ll(x) for x in range(0, length + 1, 100)]
    stops = [(f"{rid}S{i}", f"정류소{i}", *ll(i * gap)) for i in range(length // gap + 1)]
    tmp = L.route_from_points(rid, f"R{rid}", pts, stops)
    return L.RouteLine(rid, tmp.name, pts, tmp.stops, "102", [(0.0, SEG_ID)])


def veh(rid: str, stop_idx: int, vid: str = "288041015", s: float | None = None) -> dict:
    v = {"veh_id": vid, "plate_no": f"충남72자{vid[-4:]}", "stop_id": f"{rid}S{stop_idx}",
         "low_flag": "1"}
    if s is not None:
        lat, lng = ll(s)
        v["lat"], v["lng"] = f"{lat:.7f}", f"{lng:.7f}"
    return v


class FakeClient:
    """호출 시각·동시 호출 수를 기록한다. responses[route_id]는 리스트 또는 함수(호출 번호 → 리스트/예외)."""

    def __init__(self, clock, delay: float = 0.0) -> None:
        self.clock = clock
        self.delay = delay
        self.calls: list[tuple[str, float, float]] = []    # (route_id, 시작, 끝)
        self.n: dict[str, int] = {}
        self.responses: dict = {}
        self.delays: dict[str, float] = {}
        self.inflight = self.max_inflight = 0

    async def fetch(self, rid: str) -> list[dict]:
        self.inflight += 1
        self.max_inflight = max(self.max_inflight, self.inflight)
        t0 = self.clock.now()
        k = self.n.get(rid, 0)
        self.n[rid] = k + 1
        try:
            d = self.delays.get(rid, self.delay)
            if d:
                await self.clock.sleep(d)
            r = self.responses.get(rid, lambda i, rid=rid: [veh(rid, 1)])
            out = r(k) if callable(r) else r
            if isinstance(out, Exception):
                raise out
            return out
        finally:
            self.inflight -= 1
            self.calls.append((rid, t0, self.clock.now()))

    def count(self, rid: str | None = None) -> int:
        return sum(1 for c in self.calls if rid is None or c[0] == rid)

    def ends(self, rid: str) -> list[float]:
        return [e for r, _, e in self.calls if r == rid]

    async def aclose(self) -> None:
        pass


class HubCase(unittest.IsolatedAsyncioTestCase):
    route_ids = ("A", "B", "C", "D", "E")

    def make(self, speed: float = SPEED, delay: float = 0.0, **settings) -> None:
        self.clock = ScaledClock(T0, speed)
        self.client = FakeClient(self.clock, delay)
        self.routes = {r: make_line(r) for r in self.route_ids}
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.hub = LocationHub(self.routes, self.client, settings=RealtimeSettings(**settings),
                               clock=self.clock, raw_log_dir=Path(self.tmp.name))
        self.hub.start()
        self.addAsyncCleanup(self.hub.stop)

    async def wait_sim(self, seconds: float) -> None:
        await self.clock.sleep(seconds)

    async def until(self, cond, sim_timeout: float = 60.0) -> bool:
        end = self.clock.now() + sim_timeout
        while self.clock.now() < end:
            if cond():
                return True
            await asyncio.sleep(0.005)
        return cond()


class TestHubBasics(HubCase):
    async def test_01_first_request_calls_once(self):
        self.make()
        r = await self.hub.get_route("A")
        self.assertEqual(self.client.count("A"), 1)
        self.assertFalse(r["pending"])
        self.assertEqual(len(r["vehicles"]), 1)
        self.assertEqual(r["vehicles"][0]["veh_id"], "288041015")

    async def test_02_concurrent_requests_single_flight(self):
        self.make(delay=1.0)
        res = await asyncio.gather(*(self.hub.get_route("A") for _ in range(10)))
        self.assertEqual(self.client.count("A"), 1)
        self.assertTrue(all(len(r["vehicles"]) == 1 for r in res))

    async def test_03_cache_within_interval(self):
        self.make(interval_s=15)
        r1 = await self.hub.get_route("A")
        await self.wait_sim(5)
        r2 = await self.hub.get_route("A")
        self.assertEqual(self.client.count("A"), 1)
        self.assertGreater(r2["age_s"], r1["age_s"] + 3)

    async def test_04_active_route_refreshes_every_interval(self):
        self.make(interval_s=15)
        q = self.hub.subscribe(["A"])
        self.addCleanup(self.hub.unsubscribe, q)
        await self.until(lambda: self.client.count("A") >= 5, 120)
        ends = self.client.ends("A")
        gaps = [b - a for a, b in zip(ends, ends[1:])]
        self.assertGreaterEqual(len(gaps), 4)
        for g in gaps:
            self.assertGreaterEqual(g, 15 - 0.01)
            self.assertLess(g, 15 + 3)               # 타이머 해상도 여유
        self.assertGreaterEqual(q.qsize(), 4)        # 갱신마다 구독자에게 알림

    async def test_05_idle_stops_then_resumes(self):
        # idle(15초) < interval(30초): 비활성이 된 뒤에도 캐시가 interval 안인 경우를 만들 수 있다
        self.make(speed=20, interval_s=30, idle_timeout_s=15, empty_interval_s=60)
        await self.hub.get_route("A")
        await self.until(lambda: not self.hub.states["A"].active, 40)
        self.assertFalse(self.hub.states["A"].active)
        n = self.client.count("A")
        # 비활성이지만 캐시가 30초 안 → 호출 없이 캐시, 활성으로
        r = await self.hub.get_route("A")
        self.assertEqual(self.client.count("A"), n)
        self.assertTrue(self.hub.states["A"].active)
        self.assertFalse(r["pending"])
        # 다시 비활성 → 캐시가 30초를 넘긴 뒤 요청하면 즉시 호출
        await self.until(lambda: not self.hub.states["A"].active, 40)
        await self.until(lambda: self.clock.now() - self.hub.states["A"].fetched_at > 31, 40)
        n = self.client.count("A")
        await self.wait_sim(40)
        self.assertEqual(self.client.count("A"), n)      # 비활성 동안 갱신 멈춤
        await self.hub.get_route("A")
        self.assertEqual(self.client.count("A"), n + 1)

    async def test_06_min_gap_and_single_inflight(self):
        self.make(delay=0.3, min_gap_s=0.5, interval_s=10)
        q = self.hub.subscribe(list(self.route_ids))
        self.addCleanup(self.hub.unsubscribe, q)
        await self.until(lambda: self.client.count() >= 25, 120)
        calls = sorted(self.client.calls, key=lambda c: c[1])
        for prev, cur in zip(calls, calls[1:]):
            self.assertGreaterEqual(cur[1] - prev[2], 0.5 - 0.01)
        self.assertEqual(self.client.max_inflight, 1)
        self.assertEqual(self.hub.max_in_flight, 1)

    async def test_07_failure_backoff_and_isolation(self):
        self.make(speed=40, interval_s=15, backoff_max_s=120)
        # A: 0번째 성공, 1~3번째 실패, 이후 성공
        self.client.responses["A"] = lambda i: (RuntimeError("SSL EOF") if 1 <= i <= 3 else [veh("A", 1)])
        q = self.hub.subscribe(["A", "B"])
        self.addCleanup(self.hub.unsubscribe, q)
        await self.until(lambda: self.client.count("A") >= 5, 400)
        ends = self.client.ends("A")
        gaps = [round(b - a) for a, b in zip(ends, ends[1:])][:4]
        # 성공 → 15, 실패1 → 30, 실패2 → 60, 실패3 → 120, 성공 → 15
        self.assertEqual(len(gaps), 4)
        for g, want in zip(gaps, (15, 30, 60, 120)):
            self.assertAlmostEqual(g, want, delta=4)
        await self.until(lambda: self.client.count("A") >= 6, 60)
        e = self.client.ends("A")
        self.assertAlmostEqual(e[5] - e[4], 15, delta=4)
        # B는 그동안 15초마다 계속 갱신됐다
        self.assertGreaterEqual(self.client.count("B"), (e[4] - e[0]) // 15 - 1)

    async def test_07b_failure_keeps_cache_stale(self):
        self.make(interval_s=15)
        self.client.responses["A"] = lambda i: RuntimeError("timeout") if i >= 1 else [veh("A", 2)]
        q = self.hub.subscribe(["A"])
        self.addCleanup(self.hub.unsubscribe, q)
        await self.until(lambda: self.hub.states["A"].error_count >= 1, 40)
        r = await self.hub.get_route("A")
        self.assertTrue(r["stale"])
        self.assertEqual(r["error_count"], 1)
        self.assertIn("timeout", r["last_error"])
        self.assertEqual(len(r["vehicles"]), 1)          # 이전 캐시 유지

    async def test_08_wait_limit_pending_then_stale(self):
        self.make(wait_max_s=5, interval_s=15)
        self.client.delays["A"] = 10.0                   # 상한보다 오래 걸리는 호출
        r = await self.hub.get_route("A")
        self.assertTrue(r["pending"])
        self.assertEqual(r["vehicles"], [])
        self.assertTrue(await self.until(lambda: self.hub.states["A"].fetched_at is not None, 20))
        self.assertEqual(self.client.count("A"), 1)      # 타임아웃돼도 호출은 끝까지
        # 캐시가 있는 상태에서 다음 갱신이 늦으면 stale
        await self.until(lambda: self.hub.states["A"].calling, 30)
        await self.wait_sim(2)                           # 캐시 나이 > interval, 호출은 아직 8초 남음
        self.assertTrue(self.hub.states["A"].calling)
        r = await self.hub.get_route("A")
        self.assertTrue(r["stale"])
        self.assertFalse(r["pending"])
        self.assertEqual(len(r["vehicles"]), 1)
        self.assertEqual(self.client.count("A"), 1)      # 두 번째 호출이 끝나기 전(진행 중 1개)


class TestTrackerAndSerialize(HubCase):
    async def test_09_tracker_drops_missing_vehicles(self):
        self.make(interval_s=15)
        seq = [[veh("A", 1, "288041015", s=600), veh("A", 3, "285041697")],
               [veh("A", 1, "288041015", s=700)]]
        self.client.responses["A"] = lambda i: seq[min(i, 1)]
        r = await self.hub.get_route("A")
        self.assertEqual({v["veh_id"] for v in r["vehicles"]}, {"288041015", "285041697"})
        q = self.hub.subscribe(["A"])
        self.addCleanup(self.hub.unsubscribe, q)
        await self.until(lambda: self.client.count("A") >= 2, 30)
        r = self.hub.snapshot("A")
        self.assertEqual([v["veh_id"] for v in r["vehicles"]], ["288041015"])
        self.assertEqual(r["vehicles"][0]["source"], "gps")
        self.assertAlmostEqual(r["vehicles"][0]["s"], 700, delta=1)

    async def test_10_serialize(self):
        self.make()
        r = await self.hub.get_route("A")
        v = r["vehicles"][0]
        self.assertEqual(v["segment_id"], str(SEG_ID))
        self.assertIsInstance(v["segment_id"], str)
        self.assertTrue(r["fetched_at"].endswith("+09:00"))
        self.assertEqual(v["stop_name"], "정류소1")
        json.dumps(r, ensure_ascii=False)              # JSON으로 내보낼 수 있다

    async def test_11_raw_log_format(self):
        self.make(log_raw=True)
        self.client.responses["B"] = lambda i: RuntimeError("boom")
        await self.hub.get_route("A")
        await self.hub.get_route("B")
        path = Path(self.tmp.name) / "2026-11-20" / "loc.jsonl"
        lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(lines), 2)
        ok, bad = lines
        self.assertEqual(set(ok), {"ts", "route_id", "ms", "vehicles"})
        self.assertEqual(set(bad), {"ts", "route_id", "error"})
        datetime.fromisoformat(ok["ts"])
        self.assertTrue(ok["ts"].endswith("+09:00"))
        # analysis/replay_locate.py와 재생 클라이언트가 그대로 읽는다
        rows = load_loc(path)
        self.assertEqual(rows["A"][0][1]["vehicles"][0]["veh_id"], "288041015")


def at(hhmm: str, day: int = 20) -> float:
    return datetime(2026, 11, day, int(hhmm[:2]), int(hhmm[2:]), tzinfo=KST).timestamp()


def tt(*deps: str, weekday="1", saturday="0", holiday="0") -> list[dict]:
    return [{"departure": d, "weekday": weekday, "saturday": saturday, "holiday": holiday, "vacation": "0"}
            for d in deps]


class TestPickNext(unittest.TestCase):
    def test_12a_first_share_alternates(self):
        recent: list[str] = []
        kinds = []
        for _ in range(20):
            rid, kind = S.pick_next(["NEW"], [(0.0, 0, "OLD")], recent, 0.5)
            kinds.append(kind)
            recent = (recent + [kind])[-20:]
        self.assertEqual(kinds.count(S.FIRST), 10)
        self.assertNotIn("first,first", ",".join(kinds))   # 0.5 = 두 번에 한 번

    def test_12b_first_without_regular_is_unbounded(self):
        recent = [S.FIRST] * 10
        self.assertEqual(S.pick_next(["N"], [], recent, 0.5), ("N", S.FIRST))
        self.assertEqual(S.pick_next(["N"], [(0, 0, "R")], recent, 1.0), ("N", S.FIRST))

    def test_12c_regular_oldest_then_interest(self):
        due = [(10.0, 0, "A"), (5.0, 0, "B"), (5.0, 3, "C")]
        self.assertEqual(S.pick_next([], due, [], 0.5), ("C", S.REGULAR))
        self.assertEqual(S.pick_next([], due[:2], [], 0.5), ("B", S.REGULAR))
        self.assertIsNone(S.pick_next([], [], [], 0.5))


class TestServiceWindows(unittest.TestCase):
    D = date(2026, 11, 20)        # 목요일

    def test_15a_run_minutes(self):
        self.assertAlmostEqual(S.run_minutes(15000, 15, 30), 90)

    def test_15b_boundaries_and_merge(self):
        w = S.windows_for_day(tt("0600", "0630"), self.D, run_min=40, lead_min=10)
        self.assertEqual(w, [(at("0550"), at("0710"))])
        self.assertFalse(S.in_window(w, at("0549")))
        self.assertTrue(S.in_window(w, at("0550")))
        self.assertTrue(S.in_window(w, at("0709")))
        self.assertFalse(S.in_window(w, at("0710")))

    def test_15c_midday_gap_gives_two_windows(self):
        w = S.windows_for_day(tt("0700", "0800", "1500"), self.D, run_min=60, lead_min=10)
        self.assertEqual(w, [(at("0650"), at("0900")), (at("1450"), at("1600"))])
        self.assertFalse(S.in_window(w, at("1200")))
        self.assertEqual(S.next_start(w, at("1200")), at("1450"))
        self.assertIsNone(S.next_start(w, at("1700")))

    def test_15d_day_flags(self):
        rows = tt("0700", weekday="0", saturday="1") + tt("0900", weekday="1")
        self.assertEqual(S.windows_for_day(rows, self.D, 30, 10), [(at("0850"), at("0930"))])
        sat = date(2026, 11, 21)
        self.assertEqual(S.windows_for_day(rows, sat, 30, 10), [(at("0650", 21), at("0730", 21))])
        self.assertEqual(S.windows_for_day(rows, date(2026, 11, 22), 30, 10), [])   # 일요일 운행 없음
        self.assertEqual(S.day_kind(date(2026, 11, 22)), "holiday")

    def test_15e_past_midnight(self):
        rows = tt("2200", "2330", "0010", weekday="1", saturday="1")
        # 0010은 전날 운행의 연장. 21일(토)의 구간에는 20일(목) 운행분 23:20~다음날 01:00이 넘어온다
        w = S.windows_for_day(rows, date(2026, 11, 21), run_min=50, lead_min=10)
        self.assertTrue(S.in_window(w, at("0030", 21)))
        self.assertTrue(S.in_window(w, at("0059", 21)))
        self.assertFalse(S.in_window(w, at("0101", 21)))
        self.assertTrue(S.in_window(w, at("2330", 21)))   # 토요일 플래그 1
        self.assertEqual(S.service_departures(rows, "weekday"), [22 * 60, 23 * 60 + 30, 24 * 60 + 10])

    def test_15f_unknown_timetable(self):
        self.assertIsNone(S.windows_for_day([], self.D, 30, 10))


class TestSchedulerPolicy(HubCase):
    route_ids = tuple(f"R{i:02d}" for i in range(30))

    async def test_12_first_requests_do_not_starve_regular(self):
        self.make(delay=0.2, min_gap_s=0.5, interval_s=10, first_request_share=0.5)
        q = self.hub.subscribe(["R00", "R01", "R02", "R03"])
        self.addCleanup(self.hub.unsubscribe, q)
        await self.until(lambda: self.client.count() >= 4, 20)
        await self.wait_sim(10)
        for i in range(4, 30):                               # 새 노선은 빈 노선(60초)이라 몰린 동안 정기 후보가 안 됨
            self.client.responses[f"R{i:02d}"] = []
        tasks = [asyncio.create_task(self.hub.get_route(f"R{i:02d}")) for i in range(4, 30)]
        await asyncio.gather(*tasks)
        await self.until(lambda: all(self.client.count(f"R{i:02d}") for i in range(4, 30)), 60)
        hist = list(self.hub._history)
        idx = [i for i, h in enumerate(hist) if h[2] == "first"][4:]   # 몰린 첫 요청 26개
        burst = hist[idx[0]:idx[-1] + 1]
        t_lo, t_hi = burst[0][0], burst[-1][0]
        self.assertGreater(t_hi - t_lo, 15)                  # 몰린 기간이 갱신 간격보다 길다
        # 그동안에도 보고 있던 노선은 약 10초 간격으로 갱신된다(첫 요청 상한 0.5 덕분)
        for rid in ("R00", "R01", "R02", "R03"):
            ends = [e for e in self.client.ends(rid) if t_lo - 10 <= e <= t_hi]
            gaps = [b - a for a, b in zip(ends, ends[1:])]
            self.assertGreaterEqual(len(gaps), 1, rid)
            self.assertLess(max(gaps), 10 + 4, rid)
        self.assertGreaterEqual(sum(1 for h in burst if h[2] == "regular"), 4)

    async def test_12b_firsts_back_to_back_without_regular(self):
        self.make(min_gap_s=0.5)
        await asyncio.gather(*(self.hub.get_route(f"R{i:02d}") for i in range(10)))
        await self.until(lambda: len(self.hub._history) >= 10, 30)
        self.assertEqual([h[2] for h in self.hub._history][:10], ["first"] * 10)

    async def test_13_overload_stretches_evenly(self):
        self.make(delay=0.2, min_gap_s=0.5, interval_s=10)
        q = self.hub.subscribe(list(self.route_ids))        # 30개 × 0.7초 = 21초 > 10초
        self.addCleanup(self.hub.unsubscribe, q)
        await self.until(lambda: self.client.count() >= 30 * 4, 200)
        gaps = []
        for rid in self.route_ids:
            ends = self.client.ends(rid)
            self.assertGreaterEqual(len(ends), 3, rid)        # 굶는 노선 없음
            gaps += [b - a for a, b in zip(ends[1:], ends[2:])]
        gaps.sort()
        med = gaps[len(gaps) // 2]
        self.assertGreater(med, 15)                          # 10초보다 길어짐
        self.assertLess(gaps[-1], med * 1.3)                 # 고르게
        st = self.hub.status()
        self.assertIsNotNone(st["actual_interval_s"]["median"])

    async def test_14_empty_and_override_intervals(self):
        self.make(interval_s=15, empty_interval_s=60)
        self.client.responses["R00"] = []                    # 빈 노선
        r = await self.hub.get_route("R00")                  # 빈 노선도 첫 요청은 즉시
        self.assertEqual(self.client.count("R00"), 1)
        self.assertEqual(r["vehicles"], [])
        st = self.hub.states["R00"]
        self.assertEqual(st.interval, 60)
        self.assertAlmostEqual(st.next_due - st.last_call_end, 60)
        self.hub.settings.route_interval_override_s["R01"] = 40
        await self.hub.get_route("R01")
        st = self.hub.states["R01"]
        self.assertAlmostEqual(st.next_due - st.last_call_end, 40)
        await self.hub.get_route("R02")
        st = self.hub.states["R02"]
        self.assertAlmostEqual(st.next_due - st.last_call_end, 15)


class TestOffhours(HubCase):
    route_ids = ("A", "B")

    def make_tt(self, start: float, speed: float = SPEED, deps=("1800",), **settings):
        self.make(speed=speed, **settings)
        self.clock.start = start
        self.clock._m0 = time.perf_counter()
        self.hub.timetable = {"A": tt(*deps), "B": []}      # 3km 노선: 소요 12 + 30 = 42분

    async def test_15_1a_offhours_no_calls(self):
        self.make_tt(T0)
        q = self.hub.subscribe(["A"])
        self.addCleanup(self.hub.unsubscribe, q)
        r = await self.hub.get_route("A")
        await self.wait_sim(60)
        self.assertEqual(self.client.count("A"), 0)
        self.assertEqual(r["service"], "offhours")
        self.assertEqual(r["vehicles"], [])
        self.assertTrue(r["next_service_at"].startswith("2026-11-20T17:50:00"))
        self.assertEqual(self.hub.status()["offhours"]["excluded_active_routes"], 1)
        rb = await self.hub.get_route("B")                  # 시간표 없음 → 정상 처리
        self.assertEqual(rb["service"], "unknown")
        self.assertEqual(self.client.count("B"), 1)

    async def test_15_1b_window_start_calls_subscribed_route(self):
        self.make_tt(at("1749") + 30)                       # 17:49:30
        q = self.hub.subscribe(["A"])
        self.addCleanup(self.hub.unsubscribe, q)
        await self.until(lambda: self.client.count("A") >= 1, 60)
        _, t0, _ = self.client.calls[0]
        self.assertGreaterEqual(t0, at("1750"))
        self.assertLess(t0, at("1750") + 3)
        self.assertEqual(self.hub.snapshot("A")["service"], "in_service")

    async def test_15_1c_lingering_vehicles_until_empty(self):
        self.make_tt(at("1841") + 30, interval_s=15)        # 구간 끝 18:42
        self.client.responses["A"] = lambda i: [veh("A", 1)] if i < 4 else []
        q = self.hub.subscribe(["A"])
        self.addCleanup(self.hub.unsubscribe, q)
        await self.until(lambda: self.client.count("A") >= 5, 120)
        await self.wait_sim(120)
        self.assertEqual(self.client.count("A"), 5)          # 0대가 된 뒤로는 부르지 않음
        self.assertGreater(self.client.ends("A")[-1], at("1842"))
        self.assertEqual(self.hub.snapshot("A")["service"], "offhours")

    async def test_15_1d_offhours_interval_safety_check(self):
        self.make_tt(T0, speed=150, offhours_interval_s=300)
        q = self.hub.subscribe(["A"])
        self.addCleanup(self.hub.unsubscribe, q)
        self.client.responses["A"] = []
        await self.until(lambda: self.client.count("A") >= 2, 700)
        e = self.client.ends("A")
        self.assertAlmostEqual(e[1] - e[0], 300, delta=5)
        self.assertEqual([h[2] for h in self.hub._history], ["offhours_check"] * 2)


class TestSettingsChange(HubCase):
    async def test_16a_min_gap_applies_to_next_calls(self):
        self.make(min_gap_s=0.5, interval_s=10)
        q = self.hub.subscribe(["A", "B", "C"])
        self.addCleanup(self.hub.unsubscribe, q)
        await self.until(lambda: self.client.count() >= 3, 20)
        out = self.hub.update_settings(min_gap_s=1.0)
        self.assertEqual(out["min_gap_s"], 1.0)
        n = len(self.client.calls)
        await self.until(lambda: len(self.client.calls) >= n + 6, 60)
        calls = sorted(self.client.calls, key=lambda c: c[1])[n:]
        for prev, cur in zip(calls, calls[1:]):
            self.assertGreaterEqual(cur[1] - prev[2], 1.0 - 0.01)

    async def test_16b_shorter_interval_pulls_next_due(self):
        self.make(interval_s=60)
        await self.hub.get_route("A")
        st = self.hub.states["A"]
        self.assertAlmostEqual(st.next_due - st.last_call_end, 60)
        self.hub.update_settings(interval_s=20)
        self.assertAlmostEqual(st.next_due - st.last_call_end, 20)
        self.hub.update_settings(interval_s=40)                 # 늘어난 값은 다음 호출 뒤부터
        self.assertAlmostEqual(st.next_due - st.last_call_end, 20)

    async def test_16c_validation_all_or_nothing(self):
        self.make()
        before = self.hub.get_settings()
        bad = [dict(min_gap_s=0.1), dict(interval_s=5), dict(empty_interval_s=12),   # empty < interval
               dict(offhours_interval_s=100), dict(first_request_share=0), dict(nope=1),
               dict(log_raw="yes"), dict(interval_s=20, wait_max_s=99),
               dict(route_interval_override_s={"A": 5})]
        for b in bad:
            with self.assertRaises(ValueError, msg=b):
                self.hub.update_settings(**b)
            self.assertEqual(self.hub.get_settings(), before, b)
        self.assertEqual(self.hub.update_settings(offhours_interval_s=0)["offhours_interval_s"], 0)
        self.assertEqual(self.hub.update_settings(offhours_interval_s=300)["offhours_interval_s"], 300)

    async def test_16d_route_interval_override(self):
        self.make(interval_s=15)
        await self.hub.get_route("A")
        st = self.hub.states["A"]
        out = self.hub.set_route_interval("A", 30)
        self.assertEqual(out["route_interval_override_s"], {"A": 30.0})
        with self.assertRaises(ValueError):
            self.hub.set_route_interval("A", 5)
        self.assertEqual(self.hub.get_settings()["route_interval_override_s"], {"A": 30.0})
        self.hub.set_route_interval("A", 12)                    # 줄이면 next_due 앞당김
        self.assertAlmostEqual(st.next_due - st.last_call_end, 12)
        self.assertEqual(self.hub.set_route_interval("A", None)["route_interval_override_s"], {})
        with self.assertRaises(KeyError):
            self.hub.set_route_interval("ZZ", 30)


class TestSettingsPersist(unittest.TestCase):
    def test_17_saved_file_wins_over_env(self):
        from backend.realtime import config as C
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "settings.json"
            env = {"ASANBIS_RT_INTERVAL_S": "20", "ASANBIS_RT_WAIT_MAX_S": "3", "ASANBIS_RT_LOG_RAW": "true"}
            s = C.load_settings(path, env)
            self.assertEqual((s.interval_s, s.wait_max_s, s.log_raw), (20, 3, True))   # 환경변수 > 기본값
            hub = LocationHub({"A": make_line("A")}, FakeClient(ScaledClock(T0)), settings=s,
                              settings_file=path)
            hub.update_settings(interval_s=30, route_interval_override_s={"A": 45})
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(saved["interval_s"], 30)
            s2 = C.load_settings(path, env)                       # 저장 파일 > 환경변수
            self.assertEqual((s2.interval_s, s2.wait_max_s), (30, 3))
            self.assertEqual(s2.route_interval_override_s, {"A": 45.0})
            os.environ["ASANBIS_RT_EMPTY_INTERVAL_S"] = "90"
            try:
                hub2 = LocationHub({"A": make_line("A")}, FakeClient(ScaledClock(T0)), settings_file=path)
            finally:
                del os.environ["ASANBIS_RT_EMPTY_INTERVAL_S"]
            self.assertEqual(hub2.settings.interval_s, 30)
            self.assertEqual(hub2.settings.empty_interval_s, 90)
            with self.assertRaises(ValueError):                   # 범위 밖 환경변수는 기동 거부
                C.load_settings(None, {"ASANBIS_RT_MIN_GAP_S": "0.1"})


class TestAdminApi(unittest.TestCase):
    def client_for(self, token):
        from fastapi.testclient import TestClient
        from backend.app import create_app
        from backend.settings import AppSettings
        cfg = AppSettings(admin_token=token)
        hub = LocationHub({"A": make_line("A")}, FakeClient(ScaledClock(T0)), settings=RealtimeSettings())
        return TestClient(create_app(cfg, hub, db_reader=no_db)), hub

    def test_18_admin_token(self):
        c, hub = self.client_for(None)
        with c:
            self.assertEqual(c.get("/api/admin/realtime/settings").status_code, 404)
            self.assertEqual(c.get("/api/admin/realtime/settings",
                                   headers={"X-Admin-Token": "x"}).status_code, 404)
        c, hub = self.client_for("secret")
        with c:
            self.assertEqual(c.get("/api/admin/realtime/settings").status_code, 401)
            self.assertEqual(c.get("/api/admin/realtime/settings",
                                   headers={"X-Admin-Token": "wrong"}).status_code, 401)
            h = {"X-Admin-Token": "secret"}
            r = c.patch("/api/admin/realtime/settings", json={"interval_s": 20}, headers=h)
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json(), hub.get_settings())
            self.assertEqual(hub.settings.interval_s, 20)
            r = c.patch("/api/admin/realtime/settings", json={"interval_s": 25, "min_gap_s": 0.1}, headers=h)
            self.assertEqual(r.status_code, 422)
            self.assertEqual(hub.settings.interval_s, 20)
            r = c.put("/api/admin/realtime/routes/A/interval", json={"seconds": 30}, headers=h)
            self.assertEqual(r.json()["route_interval_override_s"], {"A": 30.0})
            self.assertEqual(c.put("/api/admin/realtime/routes/ZZ/interval", json={"seconds": 30},
                                   headers=h).status_code, 404)
            r = c.delete("/api/admin/realtime/routes/A/interval", headers=h)
            self.assertEqual(r.json()["route_interval_override_s"], {})
            self.assertEqual(c.get("/api/admin/realtime/settings", headers=h).json(), hub.get_settings())


# ---------------------------------------------------------------------------- 차량 디렉터리 (3.9)
from backend.vehicles import loader as VL                       # noqa: E402
from backend.vehicles.directory import IconSet, VehicleDirectory, build_records, plate_key  # noqa: E402
from core.fleet.parse_fleet import load_json, pick_icon         # noqa: E402

ICON_RULES = load_json("icon_rules.json")


def no_db():
    raise ConnectionError("시험: DB 없음")


def vrow(key, family, fuel="ev", built="2022-09", size="large", company="ONYANG", low=True,
         region="asan", name="온양교통", model=None):
    return {"plate_key": key, "plate_no": f"충남{key[:2]}자{key[3:]}", "company_code": company,
            "company_name": name, "region": region, "model_family": family, "model_name": model or family,
            "size_class": size, "fuel": fuel, "built_ym": built, "low_floor": low}


ROWS = [vrow("72-1015", "일렉시티Ⅱ", model="일렉시티Ⅱ PEV"),
        vrow("72-1021", "카운티 뉴 브리즈", fuel="diesel", size="small", low=False),
        vrow("70-1697", "뉴슈퍼에어로시티 F/L", fuel="cng", low=False, company="SAECHEONAN",
             region="cheonan", name="새천안교통")]


class TestVehicleDirectory(unittest.TestCase):
    def icons(self, files=(), livery=None):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        for f in files:
            (Path(d.name) / f).write_bytes(b"\x89PNG")
        return IconSet(Path(d.name), "/static/icons/bus/", livery or {"asan": "asan", "cheonan": "cheonan"})

    def directory(self, files=(), livery=None):
        return VehicleDirectory(build_records(ROWS, ICON_RULES), self.icons(files, livery), "json",
                                VL.company_codes())

    def test_19_plate_key(self):
        self.assertEqual(plate_key("288041015", "충남72자1015"), "72-1015")
        self.assertEqual(plate_key("", "충남 72 자 1015"), "72-1015")
        self.assertEqual(plate_key("288041015", ""), "72-1015")
        self.assertEqual(plate_key("285041697", None), "70-1697")
        self.assertEqual(plate_key("285041697", "형식이다름"), "70-1697")
        self.assertIsNone(plate_key("123", ""))

    def test_20_match_and_pick_icon(self):
        d = self.directory()
        v = d.describe("288041015", "충남72자1015", "1")
        self.assertEqual((v["company_code"], v["company"], v["model_name"], v["fuel"]),
                         ("ONYANG", "온양교통", "일렉시티Ⅱ PEV", "ev"))
        self.assertFalse(v["unknown_vehicle"])
        for r in ROWS:
            want = pick_icon(r["model_family"], r["fuel"], int(r["built_ym"][:4]), r["size_class"], ICON_RULES)
            self.assertEqual(d.records[r["plate_key"]].icon_key, want)
        self.assertEqual(d.records["72-1015"].icon_key, "elec_A")
        self.assertIsNone(d.records["72-1021"].icon_key)          # 카운티: 규칙 없음 → null
        u = d.describe("288042099", "충남72자2099", None)          # 미등록(온양 증차 블록)
        self.assertTrue(u["unknown_vehicle"])
        self.assertEqual((u["region"], u["company"], u["company_code"], u["icon_key"]),
                         ("asan", "온양교통", "ONYANG", None))

    def test_21_icon_fallback_order(self):
        d = self.directory(["elec_A_asan.png", "common_asan.png"])
        self.assertEqual(d.describe("288041015", "충남72자1015", "1")["icon_url"],
                         "/static/icons/bus/elec_A_asan.png")                       # ①
        v = d.describe("288041021", "충남72자1021", "0")
        self.assertIsNone(v["icon_key"])
        self.assertEqual(v["icon_url"], "/static/icons/bus/common_asan.png")        # ② (icon_key null)
        self.assertIsNone(d.describe("285041697", "충남70자1697", "0")["icon_url"])  # ③ 천안 도색 없음
        d = self.directory(["greencity_aerocity_cheonan.png", "common_cheonan.png"])
        self.assertEqual(d.describe("285041697", "", "0")["icon_url"],
                         "/static/icons/bus/greencity_aerocity_cheonan.png")
        self.assertEqual(d.describe("288041015", "", "1")["icon_url"], None)        # 아산 도색 파일 없음
        d = self.directory(["greencity_aerocity_asan.png"], {"asan": "asan", "cheonan": "asan"})
        self.assertEqual(d.describe("285041697", "", "0")["icon_url"],              # cheonan:asan
                         "/static/icons/bus/greencity_aerocity_asan.png")
        self.assertEqual(d.stats()["with_icon"], 1)

    def test_22_low_floor(self):
        d = self.directory()
        self.assertFalse(d.describe("288041015", "", "0")["low_floor"])            # low_flag가 정답
        self.assertTrue(d.describe("288041015", "", None)["low_floor"])            # 모델 기본값
        self.assertTrue(d.describe("288041021", "", "1")["low_floor"])

    def test_22b_fleet_json_rows(self):
        p = ROOT / "data/fleet/fleet_2026-11-20.json"
        if not p.exists():
            self.skipTest("fleet.json 없음")
        rows, rules = VL.read_fleet_json(p)
        recs = build_records(rows, rules)
        self.assertGreater(len(recs), 500)
        self.assertIsNone(rules["size_default"]["small"])
        self.assertEqual(recs["72-1015"].company_code, "ONYANG")


class TestVehicleReload(unittest.IsolatedAsyncioTestCase):
    async def test_23_fallback_chain_and_reload(self):
        with tempfile.TemporaryDirectory() as d:
            fj = Path(d) / "fleet.json"
            fj.write_text(json.dumps({"models": [{"model_code": "e2", "model_name": "일렉시티Ⅱ PEV",
                                                  "size_class": "large", "low_floor": True}],
                                      "companies": [{"vehicles": [
                                          {"plate_key": "72-1015", "plate_no": "충남72자1015", "company": "ONYANG",
                                           "model_code": "e2", "model_family": "일렉시티Ⅱ", "fuel": "ev",
                                           "built_ym": "2022-09"}]}]}, ensure_ascii=False), encoding="utf-8")
            kw = dict(icon_dir=Path(d), icon_base_url="/i", livery_by_region={"asan": "asan"})
            # DB 실패 → json
            vd = await VL.load_directory(fleet_json=fj, db_reader=no_db, **kw)
            self.assertEqual((vd.source, len(vd.records)), ("json", 1))
            # DB 실패, json 없음 → none (서버는 뜸)
            vd0 = await VL.load_directory(fleet_json=Path(d) / "없음.json", db_reader=no_db, **kw)
            self.assertEqual((vd0.source, len(vd0.records)), ("none", 0))
            self.assertTrue(vd0.describe("288041015", "", "1")["unknown_vehicle"])
            # DB 성공(가짜 행)
            db_rule_rows = [{"rule_id": r["rule_id"], "model_family": r["family"], "fuel": r["fuel"],
                             "year_from": r["year_from"], "year_to": r["year_to"], "icon_key": r["icon"]}
                            for r in ICON_RULES["rules"]]
            vd1 = await VL.load_directory(fleet_json=None,
                                          db_reader=lambda: (ROWS, VL.rules_from_db_rows(db_rule_rows)), **kw)
            self.assertEqual((vd1.source, len(vd1.records)), ("db", 3))
            self.assertEqual(vd1.records["72-1015"].icon_key, "elec_A")

            # hub에 끼운 상태에서 바꿔 끼우는 동안에도 조회가 된다
            clock = ScaledClock(T0, SPEED)
            client = FakeClient(clock)
            client.responses["A"] = [veh("A", 1, "288041015"), veh("A", 2, "288041021")]
            hub = LocationHub({"A": make_line("A")}, client, clock=clock, settings=RealtimeSettings())
            hub.vehicles = vd0
            hub.start()
            try:
                r = await hub.get_route("A")
                self.assertTrue(all(v["unknown_vehicle"] for v in r["vehicles"]))
                stop = asyncio.Event()

                async def reader():
                    n = 0
                    while not stop.is_set():
                        hub.snapshot("A")           # 예외 없이 읽혀야 한다
                        n += 1
                        await asyncio.sleep(0)
                    return n

                t = asyncio.create_task(reader())
                hub.vehicles = await VL.load_directory(
                    fleet_json=None, db_reader=lambda: (ROWS, VL.rules_from_db_rows(db_rule_rows)), **kw)
                await asyncio.sleep(0.01)
                stop.set()
                self.assertGreater(await t, 0)
                r = hub.snapshot("A")
                self.assertEqual([v["unknown_vehicle"] for v in r["vehicles"]], [False, False])
                self.assertEqual(hub.status()["vehicle_source"], "db")
            finally:
                await hub.stop()


@unittest.skipUnless(os.getenv("ASANBIS_TEST_DB") == "1", "ASANBIS_TEST_DB=1일 때만")
class TestVehicleRealDb(unittest.TestCase):
    def test_24_v_vehicle_rows(self):
        rows, rules = VL.read_db()
        self.assertTrue(500 <= len(rows) <= 700, len(rows))
        self.assertGreater(len(rules["rules"]), 0)


class TestRequestHeaders(unittest.IsolatedAsyncioTestCase):
    """15-2. httpx MockTransport로 보낸 요청을 검사한다(네트워크 없음)."""

    async def send(self, headers):
        import httpx
        from backend.realtime.client import AsanLocationClient
        seen = []

        def handler(req: httpx.Request) -> httpx.Response:
            seen.append(req)
            return httpx.Response(200, json={"busRealLocList": [
                {"veh_id": "288041015 ", "plate_no": "충남72자1015", "lat": "36.78", "speed": "", "angle": 0}]})

        c = AsanLocationClient(headers, transport=httpx.MockTransport(handler))
        try:
            out = await c.fetch("285000245")
        finally:
            await c.aclose()
        return seen[0], out

    async def test_15_2a_browser_mode_default(self):
        from core.config import bis_headers
        req, out = await self.send(bis_headers(env={}))
        self.assertEqual(out, [{"veh_id": "288041015", "plate_no": "충남72자1015", "lat": "36.78"}])  # trim·빈 값 제거
        self.assertEqual(req.url.path, "/mobile/traffic/searchBusRealLocationDetail")
        self.assertEqual(req.content, b"busRouteId=285000245")
        self.assertTrue(req.headers["user-agent"].startswith("Mozilla/5.0"))   # 사용자 결정: 당분간 기존대로
        self.assertEqual(req.headers["origin"], "https://bus.asan.go.kr")
        self.assertEqual(req.headers["x-requested-with"], "XMLHttpRequest")

    async def test_15_2b_service_mode_user_agent(self):
        from core.config import bis_headers
        env = {"ASANBIS_UA_MODE": "service", "ASANBIS_CONTACT_EMAIL": "ops@example.com"}
        req, _ = await self.send(bis_headers(env=env))
        ua = req.headers["user-agent"]
        self.assertTrue(ua.startswith("SmartAsanBIS/0.1 (+https://bus.imagine.io.kr/about;"))
        self.assertIn("non-commercial personal project", ua)
        self.assertIn(">=10s per route", ua)
        self.assertIn("contact: ops@example.com", ua)
        self.assertEqual(req.headers["from"], "ops@example.com")
        self.assertNotIn("origin", req.headers)
        self.assertNotIn("referer", req.headers)
        self.assertTrue(all(v.isascii() for v in req.headers.values()))
        h = bis_headers(env={"ASANBIS_UA_MODE": "service"})
        self.assertNotIn("From", h)
        self.assertNotIn("contact", h["User-Agent"])
        h = bis_headers(env={"ASANBIS_UA_MODE": "service", "ASANBIS_RT_BROWSER_COMPAT": "1"})
        self.assertEqual(h["Origin"], "https://bus.asan.go.kr")
        self.assertTrue(h["User-Agent"].startswith("SmartAsanBIS/"))         # 켜도 UA는 서비스 설명
        with self.assertRaises(ValueError):
            bis_headers(env={"ASANBIS_UA_MODE": "service", "ASANBIS_SERVICE_NAME": "스마트아산"})


class TestReplayClient(unittest.IsolatedAsyncioTestCase):
    async def test_replay_returns_latest_row_before_clock(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "loc.jsonl"
            rows = [{"ts": "2026-11-20T15:00:00.000+09:00", "route_id": "A", "ms": 1, "vehicles": [{"veh_id": "1"}]},
                    {"ts": "2026-11-20T15:00:15.000+09:00", "route_id": "A", "ms": 1, "vehicles": [{"veh_id": "2"}]},
                    {"ts": "2026-11-20T15:00:30.000+09:00", "route_id": "A", "error": "SSL EOF"}]
            p.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
            c = ReplayLocationClient.from_file(p, speed=1.0, start="15:00:20")
            self.assertEqual([v["veh_id"] for v in await c.fetch("A")], ["2"])
            self.assertEqual(await c.fetch("Z"), [])          # 녹화에 없는 노선
            c.clock.start += 15                               # 15:00:35
            with self.assertRaises(RuntimeError):
                await c.fetch("A")
            c.clock.start += 600                              # 오래된 응답만 남음 → 빈 목록
            self.assertEqual(await c.fetch("A"), [])


@unittest.skipUnless(REPLAY_LOC.exists() and GRAPH.exists(), "녹화본·그래프 없음")
class TestRecordedReplay(unittest.IsolatedAsyncioTestCase):
    async def test_09b_recorded_rows_through_hub(self):
        with open(GRAPH, encoding="utf-8") as f:
            graph = json.load(f)
        rid = "285000244"                                    # 900 하행
        routes = L.routes_from_city_graph(graph, {rid})
        rows = load_loc(REPLAY_LOC)[rid]
        clock = ScaledClock(rows[100][0], 1.0)
        client = ReplayLocationClient({rid: rows}, clock)
        hub = LocationHub(routes, client, clock=clock)
        hub.start()
        try:
            r = await hub.get_route(rid)
            self.assertGreater(len(r["vehicles"]), 0)
            recorded = {v["veh_id"] for v in rows[100][1]["vehicles"]}
            self.assertEqual({v["veh_id"] for v in r["vehicles"]}, recorded)
            self.assertTrue(all(v["s"] is not None for v in r["vehicles"]))
            self.assertTrue(all(isinstance(v["segment_id"], str) for v in r["vehicles"] if v["segment_id"]))
        finally:
            await hub.stop()


if __name__ == "__main__":
    unittest.main()
