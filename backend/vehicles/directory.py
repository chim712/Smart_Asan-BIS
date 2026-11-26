"""차량 디렉터리 (backend/vehicles/directory.py, TASK 3.9).

plate_key → 운수사·차종·icon_key를 미리 계산해 둔 dict. 데이터 소스(DB·fleet.json)와 분리돼 있다(loader.py).
- 번호판 키: "충남72자1015" → "72-1015". 번호판이 비었거나 형식이 다르면 veh_id로 대신한다
  (앞 3자리 288 → 72, 285 → 70, 끝 4자리 = 번호. core.realtime.vehicle.classify와 같은 규칙).
- icon_key는 core.fleet.parse_fleet.pick_icon을 그대로 쓴다(규칙 없는 차종은 null).
- 아이콘 파일: ① {icon_key}_{livery}.png → ② common_{livery}.png → ③ 없음(icon_url null).
  icon_key가 null이면 ②부터. 응답의 icon_key는 규칙 결과 그대로 두고, 고른 파일은 icon_url로만 나타낸다.
- 아이콘 폴더는 만들 때 한 번 훑어 파일 목록을 메모리에 둔다(요청마다 파일 시스템을 보지 않음).
- 저상: 실시간 low_flag가 있으면 그 값이 정답, 없을 때만 모델 기본값.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from core.fleet.parse_fleet import pick_icon
from core.realtime.vehicle import classify

_PLATE_RE = re.compile(r"충남\s*(\d{2})\s*[가-힣]\s*(\d{4})")
PLATE_BY_PREFIX = {"288": "72", "285": "70"}


def plate_key(veh_id: str | None, plate_no: str | None) -> str | None:
    m = _PLATE_RE.search(plate_no or "")
    if m:
        return f"{m.group(1)}-{m.group(2)}"
    v = (veh_id or "").strip()
    region = PLATE_BY_PREFIX.get(v[:3])
    if region and len(v) >= 7 and v[-4:].isdigit():
        return f"{region}-{v[-4:]}"
    return None


@dataclass(frozen=True)
class VehicleRecord:
    plate_key: str
    plate_no: str
    company_code: str | None
    company: str | None
    region: str | None
    model_family: str | None
    model_name: str | None
    size_class: str | None
    fuel: str | None
    built_ym: str | None
    low_floor: bool | None        # 모델 기본값(또는 관측값)
    icon_key: str | None


def build_records(rows: list[dict], rules: dict) -> dict[str, VehicleRecord]:
    """v_vehicle 모양의 행 → plate_key별 레코드(icon_key 미리 계산)."""
    out = {}
    for r in rows:
        built = r.get("built_ym") or None
        year = int(str(built)[:4]) if built and str(built)[:4].isdigit() else None
        icon = pick_icon(r.get("model_family"), r.get("fuel"), year, r.get("size_class"), rules)
        low = r.get("low_floor")
        out[r["plate_key"]] = VehicleRecord(
            plate_key=r["plate_key"], plate_no=r.get("plate_no") or "",
            company_code=r.get("company_code"), company=r.get("company_name"), region=r.get("region"),
            model_family=r.get("model_family"), model_name=r.get("model_name"),
            size_class=r.get("size_class"), fuel=r.get("fuel"), built_ym=built,
            low_floor=None if low is None else bool(low), icon_key=icon)
    return out


class IconSet:
    def __init__(self, icon_dir: Path | None, base_url: str, livery_by_region: dict[str, str]) -> None:
        self.dir = Path(icon_dir) if icon_dir else None
        self.base_url = base_url.rstrip("/")
        self.livery_by_region = dict(livery_by_region)
        self.files: frozenset[str] = frozenset(
            p.name for p in self.dir.glob("*.png")) if self.dir and self.dir.is_dir() else frozenset()

    def livery(self, region: str | None) -> str | None:
        return self.livery_by_region.get(region or "") or self.livery_by_region.get("asan")

    def pick(self, icon_key: str | None, region: str | None) -> tuple[str | None, int]:
        """(icon_url, 단계). 단계 1 = 차종 아이콘, 2 = common, 3 = 없음."""
        lv = self.livery(region)
        if lv:
            if icon_key and f"{icon_key}_{lv}.png" in self.files:
                return f"{self.base_url}/{icon_key}_{lv}.png", 1
            if f"common_{lv}.png" in self.files:
                return f"{self.base_url}/common_{lv}.png", 2
        return None, 3


class VehicleDirectory:
    def __init__(self, records: dict[str, VehicleRecord], icons: IconSet, source: str,
                 company_codes: dict[str, str] | None = None) -> None:
        self.records = records
        self.icons = icons
        self.source = source                  # "db" | "json" | "none"
        self.company_codes = company_codes or {}   # 운수사 이름 → 코드(미등록 차량 추정용)

    def describe(self, veh_id: str, plate_no: str, low_flag: str | None) -> dict:
        key = plate_key(veh_id, plate_no)
        rec = self.records.get(key) if key else None
        live_low = None if low_flag in (None, "") else (str(low_flag).strip() == "1")
        if rec is not None:
            url, _ = self.icons.pick(rec.icon_key, rec.region)
            return {"plate_no": plate_no or rec.plate_no or None, "plate_key": key, "region": rec.region,
                    "company_code": rec.company_code, "company": rec.company,
                    "model_name": rec.model_name, "fuel": rec.fuel,
                    "low_floor": live_low if live_low is not None else rec.low_floor,
                    "icon_key": rec.icon_key, "icon_url": url, "unknown_vehicle": False}
        info = classify(veh_id, plate_no)
        url, _ = self.icons.pick(None, info.region)
        return {"plate_no": plate_no or None, "plate_key": key, "region": info.region,
                "company_code": self.company_codes.get(info.company or ""), "company": info.company,
                "model_name": None, "fuel": None, "low_floor": live_low,
                "icon_key": None, "icon_url": url, "unknown_vehicle": True}

    def stats(self) -> dict:
        steps = {1: 0, 2: 0, 3: 0}
        for rec in self.records.values():
            steps[self.icons.pick(rec.icon_key, rec.region)[1]] += 1
        return {"source": self.source, "vehicles": len(self.records),
                "with_icon": steps[1], "fallback_icon": steps[2], "no_icon": steps[3],
                "icon_files": len(self.icons.files)}
