"""권역별 가닥 제안: 시 전체 그래프(graph.json)에 문서 6장의 가닥 기준을 적용한다.

가닥 = 공통 본선과 도심 쪽에서 만나는 길이 같은 노선들의 묶음.
- 방향은 route_direction 대신 도심 허브(온양온천역)와 기종점 거리로 정한다(도심 → 외곽 = 나가는 방향).
- 방향마다 그 권역 노선만으로 부분 그래프를 만들고 공통 본선(build_road_graph.trunk_path)을 구한다.
- 나가는 방향은 본선에 들어오기 직전 구간, 들어오는 방향은 본선에서 나간 직후 구간이 같은 노선끼리 묶는다.
- 가닥 이름은 그 묶음에서 운행횟수가 가장 많은 노선의 도심 쪽 기종점 이름이다.
- 공영(101)은 본선 계산에서 빼고 같은 기준으로 붙인다.

결과는 제안일 뿐이다. 확정은 관리자 테이블 route_strand에 사람이 넣는다.

python -m analysis.strand_proposal data/snapshots/2026-12-11/graph.json --groups 1,3,4,5,6 [--sql out.sql]
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

from analysis.build_road_graph import trunk_path
from core.geo import dist_m
from core.groups import default_group

HUB = (36.7821983, 127.0043188)  # 온양온천역
PUBLIC = "101"


def short(name: str) -> str:
    return re.sub(r"\s*\(.*?\)\s*", "", name or "").strip() or name


def load(path: Path):
    g = json.loads(path.read_text(encoding="utf-8"))
    stops = {s["stop_id"]: s for s in g["stops"]}
    segs = {s["segment_id"]: s for s in g["segments"]}
    rseg, rstop = defaultdict(list), defaultdict(list)
    for x in g["route_segment"]:
        rseg[x["route_id"]].append((x["seq"], x["segment_id"]))
    for x in g["route_stop"]:
        rstop[x["route_id"]].append((x["ord"], x["stop_id"]))
    routes = {}
    for r in g["routes"]:
        rid = r["route_id"]
        path = [s for _, s in sorted(rseg[rid])]
        st = [s for _, s in sorted(rstop[rid])]
        if not path or not st:
            continue
        a, b = stops[st[0]], stops[st[-1]]
        da = dist_m((a["lat"], a["lng"]), HUB)
        db = dist_m((b["lat"], b["lng"]), HUB)
        routes[rid] = {**r, "path": path, "first": a["name"], "last": b["name"], "outbound": da <= db}
    return routes, segs


def strands_for(rids, routes, segs, outbound: bool):
    """한 권역·한 방향의 노선들 → {route_id: (key, 가닥 이름)}"""
    core = [r for r in rids if routes[r]["route_type"] != PUBLIC] or list(rids)
    trips = defaultdict(int)
    for r in core:
        for s in set(routes[r]["path"]):
            trips[s] += routes[r]["trips_weekday"]
    sub = [{"id": s, "from": segs[s]["from_node"], "to": segs[s]["to_node"], "trips": t,
            "length_m": segs[s]["length_m"]} for s, t in trips.items()]
    trunk = set(trunk_path(sub)) if sub else set()

    keys = {}
    for r in rids:
        p = routes[r]["path"] if outbound else routes[r]["path"][::-1]
        i = next((k for k, s in enumerate(p) if s in trunk), None)
        keys[r] = ("off", p[0]) if i is None else ("trunk",) if i == 0 else ("link", p[i - 1])
    by_key = defaultdict(list)
    for r, k in keys.items():
        by_key[k].append(r)
    out = {}
    for k, rs in by_key.items():
        lead = max((x for x in rs if routes[x]["route_type"] != PUBLIC), default=rs[0],
                   key=lambda x: routes[x]["trips_weekday"])
        name = short(routes[lead]["first"] if outbound else routes[lead]["last"])
        for r in rs:
            out[r] = (k, name)
    return out, trunk


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("graph", type=Path)
    ap.add_argument("--groups", default="1,3,4,5,6")
    ap.add_argument("--routes-json", type=Path, help="export routes.*.json (관리자 계열 덮어쓰기 반영)")
    ap.add_argument("--sql", type=Path, help="제안을 route_strand INSERT 문으로 쓴다")
    a = ap.parse_args(argv)

    routes, segs = load(a.graph)
    group = {rid: default_group(r["route_name"]) for rid, r in routes.items()}
    if a.routes_json:
        for r in json.loads(a.routes_json.read_text(encoding="utf-8")):
            group[r["route_id"]] = r["group"]

    sql = []
    for g in a.groups.split(","):
        rids = [r for r in routes if group.get(r) == g]
        result = {}
        for outbound in (True, False):
            part = [r for r in rids if routes[r]["outbound"] == outbound]
            if part:
                res, _ = strands_for(part, routes, segs, outbound)
                result.update({r: (outbound, *v) for r, v in res.items()})
        print(f"\n=== {g}00번대: 방향 {len(rids)}개 ===")
        for outbound in (True, False):
            print(f"  [{'도심→외곽' if outbound else '외곽→도심'}]")
            by = defaultdict(list)
            for r, (ob, k, name) in result.items():
                if ob == outbound:
                    by[name].append(r)
            for name, rs in sorted(by.items(), key=lambda kv: -sum(routes[r]["trips_weekday"] for r in kv[1])):
                t = sum(routes[r]["trips_weekday"] for r in rs)
                lst = ", ".join(f"{routes[r]['route_name']}{'(공영)' if routes[r]['route_type'] == PUBLIC else ''}"
                                for r in sorted(rs, key=lambda r: routes[r]["route_name"]))
                print(f"    {name} ({t}회): {lst}")
        for r, (ob, k, name) in sorted(result.items()):
            sql.append((r, routes[r]["route_name"], name))

    if a.sql:
        lines = ["-- analysis.strand_proposal 제안 (검토 후 수정해서 넣는다)",
                 "INSERT INTO route_strand (route_id, strand_name) VALUES"]
        lines.append(",\n".join(f"  ('{r}', '{n}')  -- {nm}" for r, nm, n in sql))
        lines.append("ON DUPLICATE KEY UPDATE strand_name = VALUES(strand_name);")
        a.sql.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
