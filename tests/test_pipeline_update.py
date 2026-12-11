"""갱신 파이프라인 시험: 변경 비교·대량 손실 판정, run-all 재수집 분기, 빌더 방어. DB·시청 호출 없음.

    python -m unittest tests.test_pipeline_update -v
"""
from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from core import cli
from core.db import load_graph as LG
from core.graph.build_city_graph import unusable


def route(rid, name, geom="g", tt="t", info="i", trips=10):
    return {"route_id": rid, "route_name": name, "st_stop_name": "A", "ed_stop_name": "B",
            "trips_weekday": trips, "trips_total": trips, "geom_hash": geom, "timetable_hash": tt,
            "info_hash": info}


def stop(sid, name="정류소", lat=36.78, lng=127.0):
    return {"stop_id": sid, "name": name, "lat": lat, "lng": lng}


def old_version(n_routes=20, n_stops=20):
    return {"routes": {f"R{i}": route(f"R{i}", str(100 + i)) for i in range(n_routes)},
            "stops": {f"S{i}": stop(f"S{i}") for i in range(n_stops)}}


class CompareTest(unittest.TestCase):
    def test_unchanged_is_zero(self):
        old = old_version()
        g = {"routes": list(old["routes"].values()), "stops": list(old["stops"].values())}
        c = LG.compare(old, g)
        self.assertEqual((len(c.added), len(c.removed), len(c.geom), len(c.stops_moved)), (0, 0, 0, 0))
        self.assertFalse(c.exceeded())

    def test_loss_threshold_is_strictly_over_10pct(self):
        old = old_version(20, 20)
        keep18 = [r for k, r in old["routes"].items() if k not in ("R0", "R1")]   # 2/20 = 10%
        g = {"routes": keep18, "stops": list(old["stops"].values())}
        self.assertFalse(LG.compare(old, g).exceeded(0.10))
        keep17 = keep18[1:]                                                        # 3/20 = 15%
        c = LG.compare(old, {"routes": keep17, "stops": g["stops"]})
        self.assertTrue(c.exceeded(0.10))
        self.assertEqual([r["route_id"] for r in c.removed], ["R0", "R1", "R2"])

    def test_stop_loss_alone_triggers(self):
        old = old_version(20, 20)
        g = {"routes": list(old["routes"].values()), "stops": list(old["stops"].values())[:15]}
        c = LG.compare(old, g)
        self.assertAlmostEqual(c.stop_loss, 0.25)
        self.assertTrue(c.exceeded())

    def test_additions_do_not_trigger(self):
        old = old_version(20, 20)
        g = {"routes": list(old["routes"].values()) + [route(f"N{i}", "999") for i in range(30)],
             "stops": list(old["stops"].values())}
        self.assertFalse(LG.compare(old, g).exceeded())

    def test_stop_rename_and_move_detected(self):
        old = old_version(1, 2)
        g = {"routes": list(old["routes"].values()),
             "stops": [stop("S0", "새이름"), stop("S1", lat=36.78 + 20 / 110_574)]}
        c = LG.compare(old, g)
        self.assertEqual(c.stops_renamed, [("S0", "정류소", "새이름")])
        self.assertEqual([(s, m) for s, _, m in c.stops_moved], [("S1", 20)])

    def test_render_lists_route_names(self):
        old = old_version(3, 1)
        g = {"routes": [route("R0", "100", geom="x"), route("R1", "101", tt="y", trips=12), route("N", "999")],
             "stops": list(old["stops"].values())}
        text = LG.render(LG.compare(old, g), head="# 시험", max_loss=0.1, notes=["확인 항목"])
        self.assertIn("## 삭제 노선 (1)\n  102 (R2) A→B", text)
        self.assertIn("## 추가 노선 (1)\n  999 (N)", text)
        self.assertIn("평일 10→12회", text)
        self.assertIn("확인 항목", text)

    def test_data_hash_includes_stops(self):
        g = {"graph_hash": "h", "stops_hash": "a", "routes": [route("R0", "1")]}
        self.assertNotEqual(LG.data_hash(g), LG.data_hash({**g, "stops_hash": "b"}))


class UnusableTest(unittest.TestCase):
    def test_reasons(self):
        ok = {"shape": [[36.78, 127.0], [36.79, 127.0]], "stops": [{"stop_id": "S", "lat": 36.78, "lng": 127.0}]}
        self.assertIsNone(unusable(ok))
        self.assertIn("없음", unusable({**ok, "stops": []}))
        self.assertIn("2개 미만", unusable({**ok, "shape": [[36.78, 127.0], [36.78, 127.0]]}))
        self.assertIn("좌표 없는", unusable({**ok, "stops": [{"stop_id": "S", "lat": None, "lng": None}]}))


class RunAllTest(unittest.TestCase):
    """run-all의 재수집 분기. 단계 함수를 바꿔 끼워 순서와 인자만 본다."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.snaps = iter([root / "d1", root / "d2"])
        self.calls = []
        self.load_results = []
        self.load_kwargs = []

        def fake_load(snap, **kw):
            self.calls.append(("load", snap.name))
            self.load_kwargs.append(kw)
            return self.load_results.pop(0)

        patches = {
            "new_snapshot": lambda: next(self.snaps),
            "stage_crawl": lambda s: self.calls.append(("crawl", s.name)) or 0,
            "stage_fix": lambda s: self.calls.append(("fix", s.name)) or 0,
            "stage_build": lambda s: self.calls.append(("build", s.name)) or 0,
            "stage_load": fake_load,
            "stage_export": lambda: self.calls.append(("export",)) or 0,
            "graph_hash_of": lambda s: "H1",
        }
        for name, fn in patches.items():
            p = mock.patch.object(cli, name, fn)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(cli.time, "sleep", lambda s: self.calls.append(("sleep", s)))
        p.start()
        self.addCleanup(p.stop)

    def run_cli(self, *args):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return cli.main(["run-all", *args])

    def test_normal_load_exports(self):
        self.load_results = [LG.Result(0, "loaded", "H1", 5)]
        self.assertEqual(self.run_cli(), 0)
        self.assertEqual(self.calls, [("crawl", "d1"), ("fix", "d1"), ("build", "d1"), ("load", "d1"), ("export",)])
        self.assertEqual(self.load_kwargs[0]["on_exceed"], "hold")
        self.assertTrue((Path(self.tmp.name) / "d1" / "report.txt").exists())

    def test_held_then_second_ok_loads_second(self):
        self.load_results = [LG.Result(3, "held", "H0", None, True), LG.Result(0, "loaded", "H1", 6)]
        self.assertEqual(self.run_cli("--recrawl-wait", "7"), 0)
        self.assertIn(("sleep", 7.0), self.calls)
        self.assertEqual([c for c in self.calls if c[0] in ("crawl", "load", "export")],
                         [("crawl", "d1"), ("load", "d1"), ("crawl", "d2"), ("load", "d2"), ("export",)])
        self.assertEqual(self.load_kwargs[1]["on_exceed"], "review")
        self.assertFalse(self.load_kwargs[1]["review_extra"]["same_as_first"])

    def test_held_twice_goes_to_review(self):
        self.load_results = [LG.Result(3, "held", "H1", None, True), LG.Result(3, "review", "H1", 7, True)]
        self.assertEqual(self.run_cli(), 3)
        self.assertNotIn(("export",), self.calls)
        self.assertTrue(self.load_kwargs[1]["review_extra"]["same_as_first"])

    def test_dry_run_never_recrawls(self):
        self.load_results = [LG.Result(3, "dry-run", "H1", None, True)]
        self.assertEqual(self.run_cli("--dry-run"), 3)
        self.assertEqual(self.load_kwargs[0]["on_exceed"], "review")
        self.assertTrue(self.load_kwargs[0]["dry_run"])
        self.assertEqual([c[0] for c in self.calls], ["crawl", "fix", "build", "load"])

    def test_from_build_requires_snap_and_skips_recrawl(self):
        self.assertEqual(self.run_cli("--from", "build"), cli.EXIT_USAGE)
        snap = Path(self.tmp.name) / "old"
        self.load_results = [LG.Result(3, "review", "H1", 8, True)]
        self.assertEqual(self.run_cli("--snap", str(snap), "--from", "build"), 3)
        self.assertEqual(self.calls, [("build", "old"), ("load", "old")])

    def test_crawl_failure_stops(self):
        with mock.patch.object(cli, "stage_crawl", lambda s: 2):
            self.assertEqual(self.run_cli(), 2)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
