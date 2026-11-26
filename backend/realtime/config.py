"""실행 중 조정 설정 (backend/realtime/config.py, TASK 3.3.6·5.2).

폴러·캐시는 숫자를 코드에 두지 않고 매번 RealtimeSettings에서 읽는다.
- 기동값 우선순위: 저장 파일(settings.json) > 환경변수(ASANBIS_RT_<대문자 이름>) > 기본값.
- 바꾸는 값은 validate_changes()로 모두 검사한 뒤 한꺼번에 적용한다(하나라도 틀리면 아무것도 바꾸지 않음).
- 허용 범위 하한(특히 min_gap_s 0.2초, interval_s 10초)은 시청 서버 보호용이다. 풀지 않는다.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path

log = logging.getLogger("asanbis.realtime")


@dataclass
class RealtimeSettings:
    min_gap_s: float = 0.5             # 연속 시청 호출 최소 간격
    interval_s: float = 15.0           # 차량 있는 활성 노선 갱신 간격
    empty_interval_s: float = 60.0     # 빈 노선 갱신 간격
    offhours_interval_s: float = 0.0   # 운행 시간 밖 확인 간격. 0 = 부르지 않음
    offhours_lead_min: float = 10.0    # 출발 몇 분 전부터 운행 구간으로 볼지
    route_interval_override_s: dict[str, float] = field(default_factory=dict)
    idle_timeout_s: float = 60.0       # 요청·구독 없으면 비활성
    wait_max_s: float = 5.0            # 요청이 갱신 결과를 기다리는 상한
    backoff_max_s: float = 120.0       # 실패 시 최대 간격
    first_request_share: float = 0.5   # 첫 요청이 쓸 수 있는 호출 비율 상한
    offhours_enabled: bool = True      # 운행 없는 시간대 제외
    offhours_speed_kmh: float = 15.0   # 운행 소요시간 추정 속도
    offhours_margin_min: float = 30.0  # 운행 소요시간 추정 여유
    log_raw: bool = False              # 원본 응답 기록(3.7)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["route_interval_override_s"] = dict(self.route_interval_override_s)
        return d


NAMES = [f.name for f in fields(RealtimeSettings)]
BOOL = {"offhours_enabled", "log_raw"}
OVERRIDE = "route_interval_override_s"
OVERRIDE_RANGE = (10.0, 1800.0)
# 고정 범위. None은 다른 설정값에 따라 정해짐(_range 참고)
RANGES: dict[str, tuple[float | None, float]] = {
    "min_gap_s": (0.2, 5.0),
    "interval_s": (10.0, 300.0),
    "empty_interval_s": (None, 600.0),        # 하한 = interval_s
    "offhours_interval_s": (300.0, 3600.0),   # 또는 0
    "offhours_lead_min": (0.0, 60.0),
    "idle_timeout_s": (15.0, 600.0),
    "wait_max_s": (1.0, 15.0),
    "backoff_max_s": (None, 600.0),           # 하한 = interval_s
    "first_request_share": (0.1, 1.0),
    "offhours_speed_kmh": (5.0, 40.0),
    "offhours_margin_min": (0.0, 120.0),
}


def _num(name: str, v) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError(f"{name}: 숫자가 아님 ({v!r})")
    v = float(v)
    if v != v or v in (float("inf"), float("-inf")):
        raise ValueError(f"{name}: 유한한 숫자가 아님")
    return v


def _check(s: RealtimeSettings) -> None:
    """설정 전체를 검사한다. 틀리면 ValueError(이유 모두)."""
    errs = []
    for name, (lo, hi) in RANGES.items():
        v = getattr(s, name)
        if name == "offhours_interval_s" and v == 0:
            continue
        lo = s.interval_s if lo is None else lo
        if not (lo <= v <= hi):
            extra = " 또는 0" if name == "offhours_interval_s" else ""
            errs.append(f"{name}={v}: 허용 범위 {lo:g}~{hi:g}{extra}")
    for rid, v in s.route_interval_override_s.items():
        if not (OVERRIDE_RANGE[0] <= v <= OVERRIDE_RANGE[1]):
            errs.append(f"{OVERRIDE}[{rid}]={v}: 허용 범위 {OVERRIDE_RANGE[0]:g}~{OVERRIDE_RANGE[1]:g}")
    if errs:
        raise ValueError("; ".join(errs))


def apply_changes(cur: RealtimeSettings, changes: dict) -> RealtimeSettings:
    """바뀐 새 설정 객체를 돌려준다(cur는 건드리지 않음). 이름·형식·범위가 하나라도 틀리면 ValueError."""
    unknown = [k for k in changes if k not in NAMES]
    if unknown:
        raise ValueError(f"알 수 없는 설정: {', '.join(unknown)}")
    vals = {}
    for k, v in changes.items():
        if k in BOOL:
            if not isinstance(v, bool):
                raise ValueError(f"{k}: true/false가 아님 ({v!r})")
            vals[k] = v
        elif k == OVERRIDE:
            if not isinstance(v, dict):
                raise ValueError(f"{k}: {{route_id: 초}} 형식이 아님")
            vals[k] = {str(r): _num(f"{k}[{r}]", x) for r, x in v.items()}
        else:
            vals[k] = _num(k, v)
    new = replace(cur, **vals)
    if OVERRIDE not in vals:
        new.route_interval_override_s = dict(cur.route_interval_override_s)
    _check(new)
    return new


def diff(old: RealtimeSettings, new: RealtimeSettings) -> dict[str, tuple]:
    a, b = old.as_dict(), new.as_dict()
    return {k: (a[k], b[k]) for k in NAMES if a[k] != b[k]}


# ---------------------------------------------------------------------------- 읽기·쓰기
def _from_env(env) -> dict:
    out = {}
    for name in NAMES:
        raw = env.get("ASANBIS_RT_" + name.upper())
        if raw is None or raw.strip() == "":
            continue
        raw = raw.strip()
        if name in BOOL:
            out[name] = raw.lower() in ("1", "true", "yes", "on")
        elif name == OVERRIDE:
            out[name] = json.loads(raw)
        else:
            out[name] = float(raw)
    return out


def load_settings(path: Path | None = None, env=None) -> RealtimeSettings:
    """저장 파일 > 환경변수 > 기본값. 범위가 틀린 값이 있으면 기동을 멈춘다(ValueError)."""
    s = apply_changes(RealtimeSettings(), _from_env(os.environ if env is None else env))
    if path is not None and Path(path).exists():
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
        saved = {k: v for k, v in saved.items() if k in NAMES}   # 없어진 설정은 무시
        s = apply_changes(s, saved)
    return s


def save_changes(path: Path, s: RealtimeSettings, changed: list[str]) -> None:
    """실행 중 바꾼 항목만 저장 파일에 더한다(바꾼 적 없는 항목은 계속 환경변수·기본값을 따름).
    임시 파일에 쓴 뒤 바꿔 끼운다(쓰는 도중 끊겨도 이전 파일이 남음)."""
    path = Path(path)
    saved = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            saved = json.load(f)
    cur = s.as_dict()
    saved.update({k: cur[k] for k in changed})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(saved, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
