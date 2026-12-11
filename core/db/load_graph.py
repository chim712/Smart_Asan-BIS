#!/usr/bin/env python3
"""build_city_graph.py 출력을 MariaDB에 새 버전으로 적재한다(④).

- 활성 버전과 data_hash가 같으면 아무것도 하지 않는다(변경 없음 → 데이터 수정 없음).
- 다르면 활성 버전과 비교한 변경 내역을 출력하고 diff.txt(기본: graph.json과 같은 폴더)에 쓴다.
- **대량 손실 안전장치**: 활성 버전에 있던 노선 또는 정류소가 --max-loss(기본 5%)를 넘게 없어졌으면
  전환하지 않는다. 단독 실행은 status='review'로 넣고(검토 대기) exit 3, core.cli run-all은 먼저 재수집한다.
  검토 후 `python -m core.cli approve <version_id>` 또는 `reject <version_id>`.
- 그 밖에는 새 version_id로 전 테이블을 넣고(status=loading → ready), 한 트랜잭션으로 current_version을 전환한다.
- 최근 --keep 개 버전만 남기고 오래된 버전은 지운다(FK CASCADE). 검토 대기(review) 버전은 지우지 않는다.

종료 코드: 0 적재·전환 또는 변경 없음, 2 그래프 검증 실패, 3 검토 대기(대량 손실).
접속 정보는 core/config.py 가 .env(또는 환경변수)에서 읽는다. 프로젝트 루트에서 모듈로 실행한다.

    python -m core.db.load_graph data/snapshots/2026-12-01/graph.json
    python -m core.db.load_graph graph.json --dry-run      # 변경 내역·판정만
    python -m core.db.load_graph graph.json --no-activate  # 넣기만 하고 전환은 수동
    python -m core.db.load_graph graph.json --force        # 판정을 건너뛰고 적재·전환(사람이 확인한 뒤에만)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

import pymysql

from core.config import db_params
from core.geo import dist_m
from core.graph.build_city_graph import FATAL_PREFIXES
from core.io import read_json, write_text

BATCH = 2000      # executemany 묶음 (%s만 있는 INSERT는 pymysql이 여러 행 VALUES로 합친다)
GEO_BATCH = 500   # ST_GeomFromText가 든 INSERT는 pymysql이 합치지 못하므로 직접 여러 행으로 묶는다
MAX_LOSS = 0.05   # 활성 버전 대비 노선·정류소 삭제 비율 상한
MOVED_M = 5.0     # 정류소 좌표가 이만큼 넘게 바뀌면 "위치 이동"

EXIT_OK, EXIT_FATAL, EXIT_REVIEW = 0, 2, 3


def data_hash(g: dict) -> str:
    parts = [g["graph_hash"], g.get("stops_hash", "")]
    parts += sorted(f"{r['route_id']}:{r['timetable_hash']}:{r['info_hash']}" for r in g["routes"])
    return hashlib.sha1("|".join(parts).encode()).hexdigest()


def wkt_point(lat, lng) -> str:
    return f"POINT({lng} {lat})"


def wkt_line(points) -> str:
    return "LINESTRING(" + ",".join(f"{lng} {lat}" for lat, lng in points) + ")"


def many(cur, sql, rows):
    for i in range(0, len(rows), BATCH):
        cur.executemany(sql, rows[i:i + BATCH])


def many_values(cur, head: str, row_sql: str, rows) -> None:
    """head + row_sql을 여러 행 묶어 한 번에 실행한다. 예: head="INSERT INTO stop VALUES ",
    row_sql="(%s,%s,ST_GeomFromText(%s,4326))"."""
    for i in range(0, len(rows), GEO_BATCH):
        chunk = rows[i:i + GEO_BATCH]
        cur.execute(head + ",".join([row_sql] * len(chunk)), [v for row in chunk for v in row])


# ---------------------------------------------------------------------------- 비교 (DB 없이 시험 가능)
@dataclass
class Compare:
    """활성 버전(old) 대비 새 그래프(g)의 변경 내역. old가 없으면 첫 적재."""
    routes_old: int = 0
    stops_old: int = 0
    added: list = field(default_factory=list)       # 새 그래프 route 행
    removed: list = field(default_factory=list)     # 옛 route 행(dict)
    geom: list = field(default_factory=list)        # (old, new)
    timetable: list = field(default_factory=list)
    info: list = field(default_factory=list)
    stops_added: list = field(default_factory=list)
    stops_removed: list = field(default_factory=list)
    stops_renamed: list = field(default_factory=list)   # (stop_id, old_name, new_name)
    stops_moved: list = field(default_factory=list)     # (stop_id, name, m)

    @property
    def route_loss(self) -> float:
        return len(self.removed) / self.routes_old if self.routes_old else 0.0

    @property
    def stop_loss(self) -> float:
        return len(self.stops_removed) / self.stops_old if self.stops_old else 0.0

    def exceeded(self, max_loss: float = MAX_LOSS) -> bool:
        return self.route_loss > max_loss or self.stop_loss > max_loss

    def summary(self) -> str:
        return (f"노선 추가 {len(self.added)}, 삭제 {len(self.removed)}, 선형·정류소 변경 {len(self.geom)}, "
                f"시간표 변경 {len(self.timetable)}, 기본정보 변경 {len(self.info)} / "
                f"정류소 추가 {len(self.stops_added)}, 삭제 {len(self.stops_removed)}, "
                f"이름 변경 {len(self.stops_renamed)}, 위치 이동 {len(self.stops_moved)}")

    def loss_line(self, max_loss: float = MAX_LOSS) -> str:
        return (f"삭제 비율: 노선 {len(self.removed)}/{self.routes_old} ({self.route_loss:.1%}), "
                f"정류소 {len(self.stops_removed)}/{self.stops_old} ({self.stop_loss:.1%}), "
                f"상한 {max_loss:.0%} → {'초과' if self.exceeded(max_loss) else '정상'}")

    def as_dict(self, max_loss: float = MAX_LOSS) -> dict:
        """graph_version.meta.review에 남길 요약(관리 페이지용)."""
        return {"max_loss": max_loss, "route_loss": round(self.route_loss, 4),
                "stop_loss": round(self.stop_loss, 4), "summary": self.summary(),
                "removed_routes": [r["route_id"] for r in self.removed],
                "added_routes": [r["route_id"] for r in self.added]}


def compare(old: dict, g: dict) -> Compare:
    """old = {"routes": {route_id: row}, "stops": {stop_id: row}} (fetch_version 결과)."""
    c = Compare(routes_old=len(old["routes"]), stops_old=len(old["stops"]))
    new_r = {r["route_id"]: r for r in g["routes"]}
    for rid in sorted(new_r.keys() - old["routes"].keys()):
        c.added.append(new_r[rid])
    for rid in sorted(old["routes"].keys() - new_r.keys()):
        c.removed.append(old["routes"][rid])
    for rid in sorted(new_r.keys() & old["routes"].keys()):
        o, n = old["routes"][rid], new_r[rid]
        for key, bucket in (("geom_hash", c.geom), ("timetable_hash", c.timetable), ("info_hash", c.info)):
            if o[key] != n[key]:
                bucket.append((o, n))
    new_s = {s["stop_id"]: s for s in g["stops"]}
    c.stops_added = [new_s[k] for k in sorted(new_s.keys() - old["stops"].keys())]
    c.stops_removed = [old["stops"][k] for k in sorted(old["stops"].keys() - new_s.keys())]
    for sid in sorted(new_s.keys() & old["stops"].keys()):
        o, n = old["stops"][sid], new_s[sid]
        if o["name"] != n["name"]:
            c.stops_renamed.append((sid, o["name"], n["name"]))
        d = dist_m((o["lat"], o["lng"]), (n["lat"], n["lng"]))
        if d > MOVED_M:
            c.stops_moved.append((sid, n["name"], round(d)))
    return c


def _route_label(r: dict) -> str:
    st, ed = (r.get("st_stop_name") or "").strip(), (r.get("ed_stop_name") or "").strip()
    span = f" {st}→{ed}" if st or ed else ""
    return f"{r['route_name'].strip()} ({r['route_id']}){span}"


def _by_name(rows, key=lambda r: r):
    return sorted(rows, key=lambda r: (key(r)["route_name"].strip(), key(r)["route_id"]))


def render(c: Compare, *, head: str, max_loss: float, notes: list[str] | None = None) -> str:
    """사람이 개편 자료와 대조하기 위한 상세 보고서(diff.txt)."""
    out = [head, "", "요약: " + c.summary(), c.loss_line(max_loss)]

    def section(title, lines):
        out.extend(["", f"## {title} ({len(lines)})"])
        out.extend("  " + x for x in lines)

    section("삭제 노선", [_route_label(r) for r in _by_name(c.removed)])
    section("추가 노선", [_route_label(r) for r in _by_name(c.added)])
    section("선형·정류소 변경", [_route_label(n) for _, n in _by_name(c.geom, lambda p: p[1])])
    section("시간표 변경", [f"{_route_label(n)}  평일 {o['trips_weekday']}→{n['trips_weekday']}회, "
                         f"전체 {o['trips_total']}→{n['trips_total']}회"
                         for o, n in _by_name(c.timetable, lambda p: p[1])])
    section("기본정보 변경", [_route_label(n) for _, n in _by_name(c.info, lambda p: p[1])])
    section("정류소 삭제", [f"{s['stop_id']} {s['name']}" for s in c.stops_removed])
    section("정류소 추가", [f"{s['stop_id']} {s['name']}" for s in c.stops_added])
    section("정류소 이름 변경", [f"{sid} {a} → {b}" for sid, a, b in c.stops_renamed])
    section(f"정류소 위치 이동(>{MOVED_M:g}m)", [f"{sid} {name} {m}m" for sid, name, m in c.stops_moved])
    if notes:
        section("확인할 것", notes)
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------- DB
def active(cur):
    cur.execute("SELECT v.version_id, v.graph_hash, v.data_hash, v.source_crawled_at FROM current_version c "
                "JOIN graph_version v ON v.version_id = c.version_id")
    return cur.fetchone()


def fetch_version(cur, vid) -> dict:
    cur.execute("SELECT route_id, route_name, st_stop_name, ed_stop_name, trips_weekday, trips_total, "
                "geom_hash, timetable_hash, info_hash FROM route WHERE version_id=%s", (vid,))
    cols = [d[0] for d in cur.description]
    routes = {r[0]: dict(zip(cols, r)) for r in cur.fetchall()}
    cur.execute("SELECT stop_id, name, lat, lng FROM stop WHERE version_id=%s", (vid,))
    stops = {r[0]: {"stop_id": r[0], "name": r[1], "lat": r[2], "lng": r[3]} for r in cur.fetchall()}
    return {"routes": routes, "stops": stops}


def pending_reviews(cur) -> list[tuple]:
    cur.execute("SELECT version_id, data_hash FROM graph_version WHERE status='review' ORDER BY version_id")
    return list(cur.fetchall())


def orphan_overrides(cur, g: dict) -> list[str]:
    """관리자 입력(route_group_override) 중 새 그래프에 없는 route_id. 노선 개편으로 route_id가 바뀌었을 수 있다."""
    cur.execute("SELECT route_id, group_code FROM route_group_override")
    ids = {r["route_id"] for r in g["routes"]}
    return [f"route_group_override {rid}(계열 {gc})가 새 그래프에 없음" for rid, gc in cur.fetchall()
            if rid not in ids]


def load(conn, g: dict, dhash: str, review: dict | None = None) -> int:
    """새 버전을 넣는다. review가 있으면 status='review'(검토 대기), 없으면 'ready'로 끝난다."""
    cur = conn.cursor()
    meta_obj = dict(g.get("meta", {}))
    if review is not None:
        meta_obj["review"] = review
    meta = json.dumps(meta_obj, ensure_ascii=False)
    cur.execute("INSERT INTO graph_version (source_crawled_at, graph_hash, data_hash, status, route_count, "
                "segment_count, stop_count, meta) VALUES (%s,%s,%s,'loading',%s,%s,%s,%s)",
                (g.get("meta", {}).get("source_crawled_at"), g["graph_hash"], dhash,
                 len(g["routes"]), len(g["segments"]), len(g["stops"]), meta))
    vid = cur.lastrowid
    conn.commit()
    try:
        many(cur, "INSERT INTO route VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
             [(vid, r["route_id"], r["route_name"], r["route_type"], r["route_direction"], r["company_name"],
               r["st_stop_name"], r["ed_stop_name"], r["trips_weekday"], r["trips_total"], r["group_default"],
               r["geom_hash"], r["timetable_hash"], r["info_hash"]) for r in g["routes"]])
        many(cur, "INSERT INTO route_timetable VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
             [(vid, t["route_id"], t["seq"], t["src_ord"], t["departure"], t["weekday"] == "1",
               t["saturday"] == "1", t["holiday"] == "1", t["vacation"] == "1") for t in g["timetable"]])
        many_values(cur, "INSERT INTO stop VALUES ", "(%s,%s,%s,%s,%s,%s,ST_GeomFromText(%s,4326))",
             [(vid, s["stop_id"], s["service_id"], s["name"], s["lat"], s["lng"], wkt_point(s["lat"], s["lng"]))
              for s in g["stops"]])
        many(cur, "INSERT INTO node VALUES (%s,%s,%s,%s,%s,%s)",
             [(vid, n["node_id"], n["lat"], n["lng"], n["in_deg"], n["out_deg"]) for n in g["nodes"]])
        many_values(cur, "INSERT INTO segment VALUES ", "(%s,%s,%s,%s,%s,%s,ST_GeomFromText(%s,4326))",
             [(vid, s["segment_id"], s["from_node"], s["to_node"], s["length_m"], s["trips_weekday"],
               wkt_line(s["points"])) for s in g["segments"]])
        many(cur, "INSERT INTO route_segment VALUES (%s,%s,%s,%s)",
             [(vid, x["route_id"], x["seq"], x["segment_id"]) for x in g["route_segment"]])
        many(cur, "INSERT INTO route_stop VALUES (%s,%s,%s,%s,%s,%s,%s)",
             [(vid, x["route_id"], x["ord"], x["stop_id"], x["segment_id"], x["offset_m"], x["snap_dist_m"])
              for x in g["route_stop"]])
        cur.execute("UPDATE graph_version SET status=%s WHERE version_id=%s",
                    ("review" if review is not None else "ready", vid))
        conn.commit()
    except Exception:
        conn.rollback()
        cur.execute("UPDATE graph_version SET status='failed' WHERE version_id=%s", (vid,))
        conn.commit()
        raise
    return vid


def activate(conn, vid: int, keep: int) -> None:
    """vid를 활성 버전으로 전환하고, 활성 버전을 뺀 최근 keep-1개만 남긴다.

    정리 대상은 status가 아니라 current_version 기준으로 고른다. --no-activate 후 SQL로 직접
    전환해 status가 어긋나 있어도 활성 버전은 지워지지 않고, 남은 ready/loading 버전도 정리된다.
    vid보다 오래된 검토 대기(review) 버전은 새 버전이 대신하므로 retired로 돌리고, 더 새로운 review는 남긴다.
    """
    cur = conn.cursor()
    cur.execute("UPDATE graph_version SET status='retired' WHERE version_id<>%s AND (status='active' OR "
                "version_id=(SELECT version_id FROM current_version WHERE id=1))", (vid,))
    cur.execute("UPDATE graph_version SET status='retired' WHERE status='review' AND version_id<%s", (vid,))
    cur.execute("INSERT INTO current_version (id, version_id) VALUES (1,%s) "
                "ON DUPLICATE KEY UPDATE version_id=VALUES(version_id)", (vid,))
    cur.execute("UPDATE graph_version SET status='active' WHERE version_id=%s", (vid,))
    conn.commit()
    cleanup(conn, keep)


def cleanup(conn, keep: int) -> None:
    """failed(적재 실패·거절) 버전은 모두 지우고, 나머지는 활성 버전을 뺀 최근 keep-1개만 남긴다.
    review 버전과 활성 버전은 지우지 않는다. failed는 보관 슬롯을 차지하지 않는다."""
    cur = conn.cursor()
    cur.execute("SELECT version_id FROM graph_version WHERE status='failed' AND version_id <> "
                "(SELECT version_id FROM current_version WHERE id=1)")
    old = [r[0] for r in cur.fetchall()]
    cur.execute("SELECT version_id FROM graph_version WHERE status NOT IN ('review','failed') AND version_id <> "
                "(SELECT version_id FROM current_version WHERE id=1) "
                "ORDER BY version_id DESC LIMIT 1000 OFFSET %s", (max(keep - 1, 0),))
    old += [r[0] for r in cur.fetchall()]
    for v in old:
        cur.execute("DELETE FROM graph_version WHERE version_id=%s", (v,))
    conn.commit()
    if old:
        print(f"오래된 버전 삭제: {old}")


def _status(cur, vid: int):
    cur.execute("SELECT status FROM graph_version WHERE version_id=%s", (vid,))
    row = cur.fetchone()
    return row[0] if row else None


def approve(conn, vid: int, keep: int = 3) -> None:
    """검토 대기(review) 또는 ready 버전을 활성으로 전환한다. 관리 페이지도 이 함수를 쓴다."""
    st = _status(conn.cursor(), vid)
    if st not in ("review", "ready"):
        raise ValueError(f"버전 {vid}: 상태 {st!r}는 승인할 수 없다(review 또는 ready만)")
    activate(conn, vid, keep)


def reject(conn, vid: int) -> None:
    """검토 대기 버전을 거절한다(failed → 다음 정리 때 삭제)."""
    cur = conn.cursor()
    st = _status(cur, vid)
    if st not in ("review", "ready"):
        raise ValueError(f"버전 {vid}: 상태 {st!r}는 거절할 수 없다(review 또는 ready만)")
    cur.execute("UPDATE graph_version SET status='failed' WHERE version_id=%s", (vid,))
    conn.commit()


# ---------------------------------------------------------------------------- 실행
@dataclass
class Result:
    code: int
    action: str                  # unchanged | loaded | review | held | dry-run | fatal | pending
    data_hash: str = ""
    version_id: int | None = None
    exceeded: bool = False
    summary: str = ""


def run(graph_path, *, keep: int = 3, dry_run: bool = False, no_activate: bool = False, force: bool = False,
        max_loss: float = MAX_LOSS, report_path=None, on_exceed: str = "review",
        review_extra: dict | None = None) -> Result:
    """④ 적재 본체. on_exceed: 대량 손실일 때 "review"(검토 대기로 넣기) 또는 "hold"(넣지 않기, cli 재수집용)."""
    g = read_json(graph_path)
    fatal = [s for s in g.get("meta", {}).get("issues", []) if s.startswith(FATAL_PREFIXES)]
    if fatal:
        print("그래프 검증 실패로 적재하지 않습니다:", *fatal[:10], sep="\n  ")
        return Result(EXIT_FATAL, "fatal")
    dhash = data_hash(g)
    report_path = Path(report_path) if report_path else Path(graph_path).with_name("diff.txt")

    conn = pymysql.connect(**db_params())
    try:
        cur = conn.cursor()
        cur_ver = active(cur)
        c = None
        if cur_ver:
            vid, ghash, old_dhash, old_crawled = cur_ver
            if old_dhash == dhash and not force:
                print(f"변경 없음 (활성 버전 {vid}). 적재하지 않습니다.")
                return Result(EXIT_OK, "unchanged", dhash, vid)
            c = compare(fetch_version(cur, vid), g)
            notes = orphan_overrides(cur, g)
            notes += [s for s in g.get("meta", {}).get("issues", []) if s.startswith("선형·정류소 없음")]
            head = (f"# 변경 내역: 활성 버전 {vid}(수집 {old_crawled}) → {graph_path}"
                    f"(수집 {g.get('meta', {}).get('source_crawled_at')})")
            write_text(report_path, render(c, head=head, max_loss=max_loss, notes=notes))
            print(f"활성 버전 {vid} 대비: {c.summary()}"
                  + ("" if ghash != g["graph_hash"] else " — 그래프 구조는 동일"))
            print(c.loss_line(max_loss))
            print(f"상세: {report_path}")
            for n in notes[:10]:
                print("  확인:", n)
        else:
            print("활성 버전 없음: 첫 적재")
        exceeded = bool(c and c.exceeded(max_loss)) and not force
        summary = c.summary() if c else "첫 적재"

        same = [v for v, h in pending_reviews(cur) if h == dhash]
        if same and not force:
            print(f"버전 {same[-1]}과 같은 데이터가 이미 검토 대기 중입니다. "
                  f"확인 후: python -m core.cli approve {same[-1]}")
            return Result(EXIT_REVIEW, "pending", dhash, same[-1], exceeded, summary)
        if dry_run:
            return Result(EXIT_REVIEW if exceeded else EXIT_OK, "dry-run", dhash, None, exceeded, summary)
        if exceeded and on_exceed == "hold":
            print(f"삭제 비율이 상한 {max_loss:.0%}를 넘어 적재하지 않습니다(재수집 대상).")
            return Result(EXIT_REVIEW, "held", dhash, None, True, summary)

        review = None
        if exceeded:
            review = {**c.as_dict(max_loss), "report": str(report_path), **(review_extra or {})}
        new_vid = load(conn, g, dhash, review=review)
        print(f"버전 {new_vid} 적재 완료: 노선 {len(g['routes'])}, 구간 {len(g['segments'])}, "
              f"정류소 {len(g['stops'])}")
        if review is not None:
            print(f"삭제 비율이 상한 {max_loss:.0%}를 넘어 전환하지 않았습니다(검토 대기). {report_path}를 확인한 뒤:\n"
                  f"  python -m core.cli approve {new_vid}   또는   python -m core.cli reject {new_vid}")
            return Result(EXIT_REVIEW, "review", dhash, new_vid, True, summary)
        if no_activate:
            print(f"전환하지 않았습니다. 확인 후: python -m core.cli approve {new_vid}")
        else:
            activate(conn, new_vid, keep)
            print(f"활성 버전 → {new_vid}")
        return Result(EXIT_OK, "loaded", dhash, new_vid, False, summary)
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="도시 그래프 MariaDB 적재")
    ap.add_argument("graph", help="build_city_graph.py 출력 JSON")
    ap.add_argument("--keep", type=int, default=3, help="보관할 버전 수(활성 포함, 검토 대기 제외)")
    ap.add_argument("--dry-run", action="store_true", help="변경 내역·판정만 (diff.txt는 쓴다)")
    ap.add_argument("--no-activate", action="store_true")
    ap.add_argument("--force", action="store_true", help="변경이 없거나 대량 손실이어도 적재·전환")
    ap.add_argument("--max-loss", type=float, default=MAX_LOSS, help="노선·정류소 삭제 비율 상한(기본 0.05)")
    ap.add_argument("--report", default=None, help="변경 내역 파일 (기본: graph.json 폴더의 diff.txt)")
    a = ap.parse_args(argv)
    return run(a.graph, keep=a.keep, dry_run=a.dry_run, no_activate=a.no_activate, force=a.force,
               max_loss=a.max_loss, report_path=a.report).code


if __name__ == "__main__":
    sys.exit(main())
