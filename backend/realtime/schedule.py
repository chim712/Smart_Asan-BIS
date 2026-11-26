"""스케줄 순수 함수 (backend/realtime/schedule.py, TASK 3.3.2·3.3.4).

1. 운행 구간: graph.json의 timetable로 노선마다 하루의 운행 구간(절대 시각, epoch 초)을 구한다.
   - 구간 = 출발마다 (출발 − lead) ~ (출발 + 소요시간)을 만들고 겹치는 것을 합친다.
     첫차~막차 사이에 긴 공백이 있으면 구간이 여러 개가 된다.
   - 소요시간 = 노선 길이 ÷ speed_kmh + margin_min (나중에 관측값으로 바꾼다).
   - 요일 플래그: 월~금 weekday, 토 saturday, 일 holiday. 공휴일 목록·방학(vacation)은 아직 보지 않는다.
   - 자정 넘김: 출발이 0000~0400이고 같은 노선에 저녁(18시 이후) 출발이 있으면 전날 운행의 연장으로 본다.
     그래서 D일의 구간은 (D−1일 운행에서 넘어온 것) + (D일 운행)이다.
   - 시간표가 비어 있는 노선은 None(= "unknown", 제외하지 않음).
2. 다음 노선 고르기: 첫 요청 우선(단 first_request_share 상한), 정기 갱신은 next_due가 이른 순, 같으면 관심 많은 순.
"""
from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta

from .clock import KST

DAY_FLAG = {0: "weekday", 1: "weekday", 2: "weekday", 3: "weekday", 4: "weekday", 5: "saturday", 6: "holiday"}
NIGHT_UNTIL = 4 * 60       # 0000~0400 출발
EVENING_FROM = 18 * 60     # 저녁 출발이 있으면 위 출발은 전날 연장


def _minutes(hhmm: str) -> int | None:
    t = (hhmm or "").strip().replace(":", "")
    if len(t) != 4 or not t.isdigit():
        return None
    return int(t[:2]) * 60 + int(t[2:])


def day_kind(d: date) -> str:
    return DAY_FLAG[d.weekday()]


def service_departures(rows: list[dict], kind: str) -> list[int]:
    """운행일(service day) 0시 기준 출발 분. 전날 연장 출발은 1440을 더한다."""
    deps = [(m, r) for r in rows if (m := _minutes(r.get("departure", ""))) is not None]
    has_evening = any(m >= EVENING_FROM for m, _ in deps)
    out = []
    for m, r in deps:
        if str(r.get(kind, "")).strip() != "1":
            continue
        if has_evening and m < NIGHT_UNTIL:
            m += 1440
        out.append(m)
    return sorted(set(out))


def run_minutes(length_m: float, speed_kmh: float, margin_min: float) -> float:
    return length_m / 1000.0 / speed_kmh * 60.0 + margin_min


def merge(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for a, b in sorted(intervals):
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def _midnight(d: date) -> float:
    return datetime(d.year, d.month, d.day, tzinfo=KST).timestamp()


def windows_for_day(rows: list[dict], d: date, run_min: float, lead_min: float) -> list[tuple[float, float]] | None:
    """D일(KST)에 걸치는 운행 구간(epoch 초). 시간표가 비면 None."""
    if not rows:
        return None
    iv = []
    for day in (d - timedelta(days=1), d):
        base = _midnight(day)
        for m in service_departures(rows, day_kind(day)):
            iv.append((base + (m - lead_min) * 60, base + (m + run_min) * 60))
    start, end = _midnight(d), _midnight(d + timedelta(days=1))
    return [(a, b) for a, b in merge(iv) if b > start and a < end]


def build_windows(timetable: dict[str, list[dict]], lengths: dict[str, float], d: date, *,
                  lead_min: float, speed_kmh: float, margin_min: float) -> dict[str, list | None]:
    return {rid: windows_for_day(timetable.get(rid, []), d,
                                 run_minutes(length, speed_kmh, margin_min), lead_min)
            for rid, length in lengths.items()}


def in_window(windows: list[tuple[float, float]], t: float) -> bool:
    return any(a <= t < b for a, b in windows)


def next_start(windows: list[tuple[float, float]], t: float) -> float | None:
    starts = [a for a, _ in windows if a > t]
    return min(starts) if starts else None


# ---------------------------------------------------------------------------- 다음 노선 고르기
FIRST, REGULAR = "first", "regular"


def first_allowed(recent: Sequence[str], share: float) -> bool:
    """이번에 첫 요청을 부르면 최근 호출 중 첫 요청 비율이 share 이하로 유지되는가."""
    firsts = sum(1 for k in recent if k == FIRST)
    return (firsts + 1) / (len(recent) + 1) <= share + 1e-9


def pick_next(first: Sequence[str], due: Sequence[tuple[float, int, str]], recent: Sequence[str],
              share: float) -> tuple[str, str] | None:
    """first: 첫 요청 대기열(도착 순), due: (next_due, 관심도, route_id) — 예정 시각이 지난 정기 갱신 후보.
    돌려주는 값: (route_id, FIRST|REGULAR) 또는 None."""
    if first and (not due or first_allowed(recent, share)):
        return first[0], FIRST
    if due:
        nd, _, rid = min(due, key=lambda x: (x[0], -x[1], x[2]))
        return rid, REGULAR
    return None
