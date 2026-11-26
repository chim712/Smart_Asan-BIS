"""차량 디렉터리 불러오기 (backend/vehicles/loader.py, TASK 3.9).

순서: MariaDB(v_vehicle, vehicle_icon_rule) → ASANBIS_FLEET_JSON(parse_fleet 출력) → 없음(classify만).
DB 호출은 블로킹이므로 asyncio.to_thread로 돌린다. 새 디렉터리를 다 만든 뒤 호출 쪽이 한 번에 바꿔 끼운다.
size_default는 DB에 없으므로 core/fleet/icon_rules.json의 값을 쓴다.
"""
from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from core.fleet.parse_fleet import load_json

from .directory import IconSet, VehicleDirectory, build_records

log = logging.getLogger("asanbis.vehicles")

VEHICLE_SQL = ("SELECT plate_key, plate_no, company_code, company_name, region, model_family, model_name, "
               "size_class, fuel, built_ym, low_floor FROM v_vehicle")
RULE_SQL = "SELECT rule_id, model_family, fuel, year_from, year_to, icon_key FROM vehicle_icon_rule ORDER BY rule_id"


def company_codes() -> dict[str, str]:
    return {c["name"]: c["code"] for c in load_json("companies.json")["companies"]}


def rules_from_db_rows(rows: list[dict]) -> dict:
    """vehicle_icon_rule 행 → pick_icon이 받는 모양."""
    rules = [{"rule_id": r["rule_id"], "family": r["model_family"], "fuel": r["fuel"],
              "year_from": r["year_from"], "year_to": r["year_to"], "icon": r["icon_key"]}
             for r in sorted(rows, key=lambda r: r["rule_id"])]
    return {"rules": rules, "size_default": load_json("icon_rules.json")["size_default"]}


def read_db() -> tuple[list[dict], dict]:
    import pymysql
    import pymysql.cursors

    from core.config import db_params

    conn = pymysql.connect(**db_params())
    try:
        with conn.cursor(pymysql.cursors.DictCursor) as cur:
            cur.execute(VEHICLE_SQL)
            rows = list(cur.fetchall())
            cur.execute(RULE_SQL)
            rules = rules_from_db_rows(list(cur.fetchall()))
    finally:
        conn.close()
    return rows, rules


def read_fleet_json(path: Path) -> tuple[list[dict], dict]:
    """parse_fleet 출력 → v_vehicle 모양의 행. icon_key는 저장값을 믿지 않고 규칙으로 다시 고른다."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    models = {m["model_code"]: m for m in data["models"]}
    comps = {c["code"]: c for c in load_json("companies.json")["companies"]}
    rows = []
    for c in data["companies"]:
        for v in c["vehicles"]:
            m = models.get(v["model_code"], {})
            co = comps.get(v["company"], {})
            rows.append({"plate_key": v["plate_key"], "plate_no": v["plate_no"], "company_code": v["company"],
                         "company_name": co.get("name"), "region": co.get("region"),
                         "model_family": v["model_family"], "model_name": m.get("model_name"),
                         "size_class": m.get("size_class"), "fuel": v.get("fuel"), "built_ym": v.get("built_ym"),
                         "low_floor": m.get("low_floor")})
    return rows, load_json("icon_rules.json")


def build_directory(rows, rules, source: str, icons: IconSet) -> VehicleDirectory:
    return VehicleDirectory(build_records(rows, rules), icons, source, company_codes())


async def load_directory(*, fleet_json: Path | None, icon_dir: Path | None, icon_base_url: str,
                         livery_by_region: dict[str, str], db_reader=read_db) -> VehicleDirectory:
    icons = await asyncio.to_thread(IconSet, icon_dir, icon_base_url, livery_by_region)
    try:
        rows, rules = await asyncio.to_thread(db_reader)
        d = build_directory(rows, rules, "db", icons)
        log.info("차량 디렉터리: DB %d대", len(d.records))
        return d
    except Exception as e:
        log.warning("차량 DB에 붙지 못함(%s: %s)", type(e).__name__, e)
    if fleet_json is not None and Path(fleet_json).exists():
        try:
            rows, rules = await asyncio.to_thread(read_fleet_json, Path(fleet_json))
            d = build_directory(rows, rules, "json", icons)
            log.warning("차량 디렉터리: fleet.json %d대 (%s)", len(d.records), fleet_json)
            return d
        except Exception:
            log.exception("fleet.json 읽기 실패: %s", fleet_json)
    log.warning("차량 디렉터리 없음: 지역·운수사만 추정(classify)")
    return VehicleDirectory({}, icons, "none", company_codes())
