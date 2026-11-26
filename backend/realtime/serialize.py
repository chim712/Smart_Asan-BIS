"""응답 직렬화 (backend/realtime/serialize.py, TASK 3.6).

- segment_id는 JavaScript 숫자 범위(2^53)를 넘으므로 문자열로 내보낸다.
- 시각은 KST(+09:00) ISO 문자열.
- 차량 정보(운수사·차종·아이콘)는 위치 계산과 무관하며 여기서 붙인다(describe 함수).
"""
from __future__ import annotations

from core.realtime.locate import Position, RouteLine
from core.realtime.vehicle import classify

from .clock import iso_kst


def basic_vehicle_info(veh_id: str, plate_no: str, low_flag: str | None) -> dict:
    """차량 디렉터리가 없을 때: classify로 지역·운수사만 추정한다."""
    info = classify(veh_id, plate_no)
    return {"plate_no": plate_no or None, "plate_key": None, "region": info.region,
            "company_code": None, "company": info.company, "model_name": None, "fuel": None,
            "low_floor": (low_flag == "1") if low_flag else None,
            "icon_key": None, "icon_url": None, "unknown_vehicle": True}


def position_dict(p: Position, line: RouteLine | None, describe=None) -> dict:
    plate = str(p.extra.get("plate_no", "") or "")
    low = p.extra.get("low_flag")
    low = str(low) if low is not None else None
    d = {"veh_id": p.veh_id}
    d.update((describe or basic_vehicle_info)(p.veh_id, plate, low))
    stop_name = None
    if line is not None and p.stop_idx is not None and 0 <= p.stop_idx < len(line.stops):
        stop_name = line.stops[p.stop_idx].name
    d.update({
        "state": p.state, "source": p.source, "check": p.check,
        "lat": p.lat, "lng": p.lng, "s": p.s,
        "segment_id": str(p.segment_id) if p.segment_id is not None else None,
        "offset_m": p.offset_m, "stop_idx": p.stop_idx, "stop_name": stop_name,
        "reported_idx": p.reported_idx, "info_age_s": p.info_age_s, "stale": p.stale,
    })
    return d


def route_dict(*, route_id: str, route_name: str, fetched_at: float | None, now: float,
               stale: bool, pending: bool, last_error: str | None, error_count: int,
               service: str, next_service_at: float | None, vehicles: list[dict]) -> dict:
    return {
        "route_id": route_id, "route_name": route_name,
        "fetched_at": iso_kst(fetched_at),
        "age_s": round(now - fetched_at, 1) if fetched_at is not None else None,
        "stale": stale, "pending": pending, "last_error": last_error, "error_count": error_count,
        "service": service, "next_service_at": iso_kst(next_service_at),
        "vehicles": vehicles,
    }
