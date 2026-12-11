#!/usr/bin/env python3
"""파이프라인 실행기. 단계 사이는 스냅샷 폴더의 파일로 주고받는다.

    <snap>/raw.json ─② fix→ fixed.json ─③ build→ graph.json ─④ load→ DB ─⑤ export→ frontend/public/data
    각 단계 출력은 화면과 <snap>/report.txt에, ④의 변경 내역은 <snap>/diff.txt에 남는다.

    python -m core.cli run-all                          # 새 스냅샷 폴더(data/snapshots/<오늘>)로 ①~⑤
    python -m core.cli run-all --dry-run                # ①~③ + 변경 내역·판정만 (적재·export·재수집 안 함)
    python -m core.cli run-all --snap data/snapshots/2026-12-02 --from build   # 중간부터 다시
    python -m core.cli approve 7                        # 검토 대기 버전 전환 + export
    python -m core.cli reject 7
    python -m core.cli crawl|fix|build|load|export --snap ...                    # 단계 하나만

대량 손실 안전장치(run-all): 활성 버전 대비 노선·정류소 삭제가 --max-loss(5%)를 넘으면 적재하지 않고
--recrawl-wait 초 뒤 전체를 새 스냅샷 폴더(<오늘>_2 …)로 한 번 더 수집한다. 2차가 정상이면 2차로 적재·전환,
2차도 넘으면 검토 대기(status='review')로 넣고 멈춘다(활성 버전·웹 데이터는 그대로).

종료 코드: 0 완료·변경 없음, 1 사용법 오류, 2 수집·검증 실패, 3 검토 대기.
"""
from __future__ import annotations

import argparse
import sys
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from core.config import SNAPSHOT_DIR
from core.db.load_graph import MAX_LOSS

STAGES = ("crawl", "fix", "build", "load")
EXIT_USAGE, EXIT_FAIL, EXIT_REVIEW = 1, 2, 3


# ---------------------------------------------------------------------------- 출력 기록
class _Tee:
    def __init__(self, stream, fp):
        self.stream, self.fp = stream, fp

    def write(self, s):
        self.fp.write(s)
        try:
            self.stream.write(s)
        except UnicodeEncodeError:          # Windows 콘솔(cp949)에 없는 문자: 화면에만 바꿔 쓴다
            enc = getattr(self.stream, "encoding", None) or "ascii"
            self.stream.write(s.encode(enc, "replace").decode(enc))
        return len(s)

    def flush(self):
        self.stream.flush()
        self.fp.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


@contextmanager
def tee_to(path: Path):
    """stdout·stderr를 화면과 path(덧붙이기)에 함께 쓴다."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8", newline="\n") as fp:
        out, err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = _Tee(out, fp), _Tee(err, fp)
        try:
            yield
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            sys.stdout, sys.stderr = out, err


def banner(title: str) -> None:
    print(f"\n===== {title} [{datetime.now().isoformat(timespec='seconds')}] =====", flush=True)


# ---------------------------------------------------------------------------- 단계 (시험에서 바꿔 끼울 수 있게 함수로 둔다)
def new_snapshot() -> Path:
    from core.crawl.crawl_asan import default_out
    return default_out("all").parent


def stage_crawl(snap: Path) -> int:
    from core.crawl import crawl_asan
    return crawl_asan.main(["--series", "all", "--out", str(snap / "raw.json")])


def stage_fix(snap: Path) -> int:
    from core.graph import fix_shape
    return fix_shape.main([str(snap / "raw.json"), str(snap / "fixed.json")])


def stage_build(snap: Path) -> int:
    from core.graph import build_city_graph
    return build_city_graph.main([str(snap / "fixed.json"), "--out", str(snap / "graph.json")])


def stage_load(snap: Path, **kw):
    from core.db import load_graph
    return load_graph.run(snap / "graph.json", report_path=snap / "diff.txt", **kw)


def stage_export() -> int:
    from core.web import export
    return export.main([])


def prepare(snap: Path, start: str) -> int:
    """start 단계부터 ③까지. 실패하면 그 종료 코드."""
    steps = [("① 수집", stage_crawl), ("② 선형 보정", stage_fix), ("③ 그래프 빌드·검증", stage_build)]
    first = STAGES.index(start)
    for i, (title, fn) in enumerate(steps):
        if i < first:
            continue
        banner(f"{title} {snap}")
        code = fn(snap)
        if code:
            print(f"{title} 실패(종료 코드 {code}). 고친 뒤: python -m core.cli run-all --snap {snap} "
                  f"--from {STAGES[i]}" + (f"  (수집 실패만 다시: python -m core.crawl.crawl_asan --retry "
                                           f"{snap / 'raw.json'})" if i == 0 else ""), file=sys.stderr)
            return EXIT_FAIL
    return 0


def graph_hash_of(snap: Path) -> str:
    from core.db.load_graph import data_hash
    from core.io import read_json
    return data_hash(read_json(snap / "graph.json"))


# ---------------------------------------------------------------------------- run-all
def run_all(a) -> int:
    if a.snap:
        snap = Path(a.snap)
        if a.start == "crawl" and (snap / "raw.json").exists():
            print(f"{snap / 'raw.json'}가 이미 있습니다. 원본은 덮어쓰지 않습니다. --from fix 등을 쓰세요.",
                  file=sys.stderr)
            return EXIT_USAGE
    elif a.start == "crawl":
        snap = new_snapshot()
    else:
        print("--from을 쓰려면 --snap이 필요합니다.", file=sys.stderr)
        return EXIT_USAGE

    load_kw = dict(keep=a.keep, max_loss=a.max_loss, dry_run=a.dry_run)
    with tee_to(snap / "report.txt"):
        code = prepare(snap, a.start)
        if code:
            return code
        banner("④ 적재·전환")
        # 재수집은 이번 실행에서 새로 수집했을 때만 의미가 있다.
        recrawl = a.start == "crawl" and not a.dry_run
        r = stage_load(snap, on_exceed="hold" if recrawl else "review", **load_kw)
        if r.action != "held":
            return finish(r, a)
        print(f"\n1차 수집({snap})의 삭제 비율이 상한을 넘었습니다. {a.recrawl_wait:.0f}초 뒤 전체를 다시 수집합니다.")

    time.sleep(max(a.recrawl_wait, 0))
    snap2 = new_snapshot()
    with tee_to(snap / "report.txt"):
        print(f"재수집 폴더: {snap2}")
    with tee_to(snap2 / "report.txt"):
        print(f"1차 수집 {snap}의 삭제 비율 초과로 재수집한다.")
        code = prepare(snap2, "crawl")
        if code:
            return code
        h2 = graph_hash_of(snap2)
        same = h2 == r.data_hash
        print(f"\n1차·2차 data_hash {'같음 → 시 데이터가 실제로 바뀐 것으로 보인다' if same else '다름 → 수집이 불안정했을 수 있다'}")
        banner("④ 적재·전환 (재수집)")
        r2 = stage_load(snap2, on_exceed="review", **load_kw,
                        review_extra={"first_snapshot": str(snap), "first_data_hash": r.data_hash,
                                      "second_snapshot": str(snap2), "same_as_first": same})
        return finish(r2, a)


def finish(r, a) -> int:
    if r.action == "loaded" and not a.dry_run:
        banner("⑤ 웹 데이터")
        return stage_export()
    if r.action in ("review", "pending"):
        print(f"\n검토 대기: 버전 {r.version_id}. diff.txt를 확인한 뒤 "
              f"python -m core.cli approve {r.version_id} 또는 reject {r.version_id}")
    return r.code


# ---------------------------------------------------------------------------- 승인·거절
def _connect():
    import pymysql
    from core.config import db_params
    return pymysql.connect(**db_params())


def approve(a) -> int:
    from core.db import load_graph
    conn = _connect()
    try:
        load_graph.approve(conn, a.version_id, a.keep)
    except ValueError as e:
        print(e, file=sys.stderr)
        return EXIT_USAGE
    finally:
        conn.close()
    print(f"활성 버전 → {a.version_id}")
    if a.no_export:
        return 0
    banner("⑤ 웹 데이터")
    return stage_export()


def reject(a) -> int:
    from core.db import load_graph
    conn = _connect()
    try:
        load_graph.reject(conn, a.version_id)
    except ValueError as e:
        print(e, file=sys.stderr)
        return EXIT_USAGE
    finally:
        conn.close()
    print(f"버전 {a.version_id} 거절(failed). 다음 전환 때 삭제된다(보관 수에 들지 않음).")
    return 0


# ---------------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m core.cli", description="Smart Asan BIS 파이프라인")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("run-all", help="①~⑤ (대량 손실이면 재수집 → 검토 대기)")
    p.add_argument("--snap", help=f"스냅샷 폴더 (기본: {SNAPSHOT_DIR}/<오늘>, 있으면 <오늘>_2 …)")
    p.add_argument("--from", dest="start", choices=STAGES, default="crawl")
    p.add_argument("--dry-run", action="store_true", help="④는 변경 내역·판정만, ⑤·재수집 안 함")
    p.add_argument("--max-loss", type=float, default=MAX_LOSS, help="노선·정류소 삭제 비율 상한(기본 0.05)")
    p.add_argument("--recrawl-wait", type=float, default=300.0, help="재수집 전 대기(초)")
    p.add_argument("--keep", type=int, default=3)

    for name in ("crawl", "fix", "build"):
        sub.add_parser(name, help=f"{name} 단계만").add_argument("--snap", required=True)
    p = sub.add_parser("load", help="④만 (load_graph와 같음, 대량 손실이면 검토 대기)")
    p.add_argument("--snap", required=True)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--force", action="store_true")
    p.add_argument("--max-loss", type=float, default=MAX_LOSS)
    p.add_argument("--keep", type=int, default=3)
    sub.add_parser("export", help="⑤만")

    p = sub.add_parser("approve", help="검토 대기 버전을 전환하고 export")
    p.add_argument("version_id", type=int)
    p.add_argument("--keep", type=int, default=3)
    p.add_argument("--no-export", action="store_true")
    p = sub.add_parser("reject", help="검토 대기 버전을 거절")
    p.add_argument("version_id", type=int)

    a = ap.parse_args(argv)
    if a.cmd == "run-all":
        return run_all(a)
    if a.cmd in ("crawl", "fix", "build"):
        snap = Path(a.snap)
        if a.cmd == "crawl" and (snap / "raw.json").exists():
            print(f"{snap / 'raw.json'}가 이미 있습니다.", file=sys.stderr)
            return EXIT_USAGE
        with tee_to(snap / "report.txt"):
            banner(f"{a.cmd} {snap}")
            return {"crawl": stage_crawl, "fix": stage_fix, "build": stage_build}[a.cmd](snap)
    if a.cmd == "load":
        snap = Path(a.snap)
        with tee_to(snap / "report.txt"):
            banner(f"load {snap}")
            return stage_load(snap, keep=a.keep, dry_run=a.dry_run, force=a.force, max_loss=a.max_loss).code
    if a.cmd == "export":
        return stage_export()
    if a.cmd == "approve":
        return approve(a)
    return reject(a)


if __name__ == "__main__":
    sys.exit(main())
