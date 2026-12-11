"""가닥 관리 API (backend/api/admin_strand.py).

관리자 영역 테이블 strand(계층)·route_strand(노선 지정)를 편집한다. 보호는 admin_realtime.require_admin과 같다
(ASANBIS_ADMIN_TOKEN 미설정이면 404, X-Admin-Token이 다르면 401).
편집 결과는 웹 정적 데이터에 바로 반영되지 않는다. POST /api/admin/export 로 ⑤(core.web.export)를 다시 돌린다.

DB 호출은 블로킹이므로 asyncio.to_thread로 돌린다. 테이블이 작아(가닥 수십, 노선 수백) 요청마다 접속한다.
"""
from __future__ import annotations

import asyncio
import contextlib
import io

from fastapi import APIRouter, Body, Depends, HTTPException

from .admin_realtime import require_admin

router = APIRouter(prefix="/api/admin", tags=["admin"], dependencies=[Depends(require_admin)])

_export_lock = asyncio.Lock()


def _connect():
    import pymysql
    import pymysql.cursors

    from core.config import db_params
    return pymysql.connect(**db_params(), cursorclass=pymysql.cursors.DictCursor)


def _run(fn, *args):
    """fn(cur, *args)를 한 트랜잭션으로 실행한다. HTTPException이면 되돌린다."""
    conn = _connect()
    try:
        with conn.cursor() as cur:
            out = fn(cur, *args)
        conn.commit()
        return out
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------- 조회 ----------

def _snapshot(cur) -> dict:
    cur.execute("SELECT v.version_id, v.source_crawled_at FROM current_version c "
                "JOIN graph_version v ON v.version_id = c.version_id")
    ver = cur.fetchone()
    cur.execute("SELECT group_code AS code, label, color FROM route_group_def ORDER BY sort_order")
    groups = cur.fetchall()
    cur.execute("SELECT strand_id AS id, group_code AS `group`, parent_id AS parent, name, sort_order AS `order`, "
                "note FROM strand ORDER BY group_code, sort_order, strand_id")
    strands = cur.fetchall()
    cur.execute("SELECT route_id, route_name AS name, route_type AS type, group_code AS `group`, "
                "st_stop_name AS st, ed_stop_name AS ed, trips_weekday AS trips, strand_id AS strand "
                "FROM v_route ORDER BY route_name, route_id")
    routes = cur.fetchall()
    # 활성 버전에 없는 노선에 걸린 지정(개편으로 사라진 route_id)
    cur.execute("SELECT rs.route_id, rs.strand_id AS strand FROM route_strand rs "
                "LEFT JOIN v_route r ON r.route_id = rs.route_id WHERE r.route_id IS NULL")
    orphans = cur.fetchall()
    return {"version": ver, "groups": groups, "strands": strands, "routes": routes, "orphans": orphans}


@router.get("/strands")
async def get_strands():
    return await asyncio.to_thread(_run, _snapshot)


# ---------- 가닥 편집 ----------

def _strand(cur, sid: int) -> dict:
    cur.execute("SELECT strand_id, group_code, parent_id, name FROM strand WHERE strand_id = %s", (sid,))
    row = cur.fetchone()
    if not row:
        raise HTTPException(404, f"가닥 {sid}이 없다")
    return row


def _clean_name(name) -> str:
    name = (name or "").strip()
    if not name or len(name) > 40:
        raise HTTPException(422, "가닥 이름은 1~40자")
    return name


def _check_group(cur, code: str) -> None:
    cur.execute("SELECT 1 FROM route_group_def WHERE group_code = %s", (code,))
    if not cur.fetchone():
        raise HTTPException(422, f"권역 {code}이 없다")


def _propagate_group(cur, sid: int, code: str) -> None:
    """하위 가닥 전체의 권역을 code로 맞춘다."""
    todo = [sid]
    while todo:
        cur.execute("SELECT strand_id FROM strand WHERE parent_id = %s", (todo.pop(),))
        kids = [r["strand_id"] for r in cur.fetchall()]
        for k in kids:
            cur.execute("UPDATE strand SET group_code = %s WHERE strand_id = %s", (code, k))
        todo += kids


def _create(cur, body: dict) -> dict:
    name = _clean_name(body.get("name"))
    parent = body.get("parent")
    if parent is not None:
        code = _strand(cur, int(parent))["group_code"]   # 하위는 부모 권역을 따른다
    else:
        code = str(body.get("group") or "")
        _check_group(cur, code)
    order = body.get("order")
    if order is None:   # 같은 부모의 맨 뒤
        cur.execute("SELECT COALESCE(MAX(sort_order), 0) + 1 AS o FROM strand WHERE group_code = %s AND "
                    "parent_id <=> %s", (code, parent))
        order = cur.fetchone()["o"]
    cur.execute("INSERT INTO strand (group_code, parent_id, name, sort_order, note) VALUES (%s, %s, %s, %s, %s)",
                (code, parent, name, int(order), (body.get("note") or None)))
    return {"id": cur.lastrowid}


@router.post("/strands")
async def create_strand(body: dict = Body(...)):
    return await asyncio.to_thread(_run, _create, body)


def _update(cur, sid: int, body: dict) -> dict:
    cur_row = _strand(cur, sid)
    sets, args = [], []
    if "name" in body:
        sets.append("name = %s")
        args.append(_clean_name(body["name"]))
    if "order" in body:
        sets.append("sort_order = %s")
        args.append(int(body["order"]))
    if "note" in body:
        sets.append("note = %s")
        args.append((body["note"] or "").strip()[:200] or None)
    code = cur_row["group_code"]
    if "parent" in body:
        parent = body["parent"]
        if parent is not None:
            parent = int(parent)
            p = parent
            while p is not None:   # 자기 자신이나 자기 하위 밑으로는 못 옮긴다
                if p == sid:
                    raise HTTPException(422, "자기 하위 가닥 밑으로 옮길 수 없다")
                p = _strand(cur, p)["parent_id"]
            code = _strand(cur, parent)["group_code"]
        sets.append("parent_id = %s")
        args.append(parent)
    if "group" in body and body.get("parent", cur_row["parent_id"]) is None:
        code = str(body["group"])   # 권역은 최상위 가닥에서만 바꾼다
        _check_group(cur, code)
    if code != cur_row["group_code"]:
        sets.append("group_code = %s")
        args.append(code)
    if sets:
        cur.execute(f"UPDATE strand SET {', '.join(sets)} WHERE strand_id = %s", (*args, sid))
    _propagate_group(cur, sid, code)
    return {"id": sid}


@router.patch("/strands/{sid}")
async def update_strand(sid: int, body: dict = Body(...)):
    return await asyncio.to_thread(_run, _update, sid, body)


def _delete(cur, sid: int) -> dict:
    _strand(cur, sid)
    cur.execute("SELECT COUNT(*) AS n FROM strand WHERE parent_id = %s", (sid,))
    if cur.fetchone()["n"]:
        raise HTTPException(409, "하위 가닥이 있다. 먼저 옮기거나 지운다")
    cur.execute("SELECT COUNT(*) AS n FROM route_strand WHERE strand_id = %s", (sid,))
    released = cur.fetchone()["n"]
    cur.execute("DELETE FROM strand WHERE strand_id = %s", (sid,))   # route_strand는 ON DELETE CASCADE
    return {"id": sid, "released_routes": released}


@router.delete("/strands/{sid}")
async def delete_strand(sid: int):
    return await asyncio.to_thread(_run, _delete, sid)


# ---------- 노선 지정 ----------

def _assign(cur, body: dict) -> dict:
    rids = [str(r).strip() for r in body.get("route_ids") or [] if str(r).strip()]
    if not rids:
        raise HTTPException(422, "route_ids가 비었다")
    sid = body.get("strand")
    if sid is None:
        cur.executemany("DELETE FROM route_strand WHERE route_id = %s", [(r,) for r in rids])
        return {"released": len(rids)}
    _strand(cur, int(sid))
    marks = ",".join(["%s"] * len(rids))
    cur.execute(f"SELECT route_id FROM v_route WHERE route_id IN ({marks})", rids)
    known = {r["route_id"] for r in cur.fetchall()}
    unknown = [r for r in rids if r not in known]
    if unknown:
        raise HTTPException(422, f"활성 버전에 없는 노선: {', '.join(unknown[:10])}")
    cur.executemany("INSERT INTO route_strand (route_id, strand_id) VALUES (%s, %s) "
                    "ON DUPLICATE KEY UPDATE strand_id = VALUES(strand_id)", [(r, int(sid)) for r in rids])
    return {"assigned": len(rids), "strand": int(sid)}


@router.put("/route-strands")
async def assign_routes(body: dict = Body(...)):
    """{route_ids: [...], strand: strand_id | null(지정 해제)}"""
    return await asyncio.to_thread(_run, _assign, body)


# ---------- 웹 데이터 다시 만들기 ----------

def _export() -> dict:
    from core.web import export
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = export.main([])
    return {"ok": code == 0, "code": code, "log": out.getvalue()}


@router.post("/export")
async def run_export():
    """⑤ 웹 정적 데이터(frontend/public/data)를 다시 만든다. 한 번에 하나만 돈다."""
    if _export_lock.locked():
        raise HTTPException(409, "이미 만드는 중이다")
    async with _export_lock:
        return await asyncio.to_thread(_export)
