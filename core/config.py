"""프로젝트 공통 설정. 값은 환경변수 → .env 순으로 읽는다(이미 있는 환경변수가 우선).

Windows 테스트: 프로젝트 루트의 .env
Ubuntu 배포  : systemd EnvironmentFile=/etc/asanbis.env (.env 파일 없이)
"""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]          # 프로젝트 루트 (core/의 상위)
DATA_DIR = ROOT / "data"
SNAPSHOT_DIR = DATA_DIR / "snapshots"

load_dotenv(ROOT / ".env")


# ---------------------------------------------------------------------------- 시청 BIS 요청 헤더
# 모든 시청 호출(정적 크롤러, 백엔드 위치 폴러)의 헤더는 여기서 만든다.
# analysis/record_realtime.py는 표준 라이브러리만 쓰는 단독 스크립트라 같은 값을 상수로 둔다(맞춰 고칠 것).
#
# ASANBIS_UA_MODE
#   browser (기본, 2026-11-21 사용자 결정): 지금까지와 같이 공식 화면과 같은 Origin·Referer와
#           Mozilla 형식 User-Agent를 보낸다. 서비스를 공개해 접속량이 늘 즈음 service로 바꾼다.
#   service: 서비스 설명과 소개 URL을 담은 User-Agent(+From)를 보내고 브라우저인 척하지 않는다(TASK 3.8).
#           Origin·Referer는 ASANBIS_RT_BROWSER_COMPAT=1일 때만 보낸다(이 헤더 없이 응답하는지는 미확인).
BIS_ORIGIN = "https://bus.asan.go.kr"
BIS_REFERER = {"total": BIS_ORIGIN + "/web/traffic_total_search",
               "line": BIS_ORIGIN + "/web/traffic_bus_line_Search"}
BROWSER_UA = {"crawler": "Mozilla/5.0 (X11; Linux aarch64) asan-bus-toy-crawler/0.1",
              "realtime": "Mozilla/5.0 asan-bus-toy-recorder/0.1"}


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in ("1", "true", "yes", "on")


def _ascii(name: str, value: str) -> str:
    if not value.isascii():
        raise ValueError(f"{name}에 ASCII가 아닌 문자가 있다(HTTP 헤더 값은 ASCII만 가능): {value!r}")
    return value


def user_agent(env=None) -> str:
    """서비스 설명 User-Agent(service 모드). 환경변수: ASANBIS_SERVICE_NAME/VERSION/URL/CONTACT_EMAIL."""
    e = os.environ if env is None else env
    name = e.get("ASANBIS_SERVICE_NAME") or "SmartAsanBIS"
    ver = e.get("ASANBIS_SERVICE_VERSION") or "0.1"
    url = e.get("ASANBIS_SERVICE_URL") or "https://bus.imagine.io.kr/about"
    mail = e.get("ASANBIS_CONTACT_EMAIL") or ""
    parts = [f"+{url}", "non-commercial personal project", "integrated route view of Asan city buses",
             # 노선당 10초 이상: interval_s 허용 범위 하한이라 설정을 바꿔도 항상 참
             "server-side cache, polls only routes being viewed, >=10s per route"]
    if mail:
        parts.append(f"contact: {mail}")
    return _ascii("User-Agent", f"{name}/{ver} ({'; '.join(parts)})")


def ua_mode(env=None) -> str:
    e = os.environ if env is None else env
    mode = (e.get("ASANBIS_UA_MODE") or "browser").strip().lower()
    if mode not in ("browser", "service"):
        raise ValueError(f"ASANBIS_UA_MODE는 browser 또는 service: {mode}")
    return mode


def bis_headers(page: str = "line", tool: str = "realtime", env=None) -> dict[str, str]:
    """시청 BIS 호출 헤더. page: Referer 화면(total = 통합검색, line = 노선별), tool: crawler | realtime."""
    e = os.environ if env is None else env
    h = {"Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
         "Accept": "application/json, text/javascript, */*; q=0.01",
         "X-Requested-With": "XMLHttpRequest"}
    if ua_mode(e) == "browser":
        h.update({"User-Agent": BROWSER_UA[tool], "Origin": BIS_ORIGIN, "Referer": BIS_REFERER[page]})
    else:
        h["User-Agent"] = user_agent(e)
        mail = e.get("ASANBIS_CONTACT_EMAIL") or ""
        if mail:
            h["From"] = _ascii("From", mail)
        if _truthy(e.get("ASANBIS_RT_BROWSER_COMPAT")):
            h.update({"Origin": BIS_ORIGIN, "Referer": BIS_REFERER[page]})
    for k, v in h.items():
        _ascii(k, v)
    return h


def db_params() -> dict:
    """pymysql.connect(**db_params()) 형태로 쓴다."""
    params = dict(
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.environ["DB_USER"],
        password=os.getenv("DB_PASSWORD", ""),
        database=os.getenv("DB_NAME", "asan_bis"),
        charset="utf8mb4",
        autocommit=False,
    )
    if os.getenv("DB_SOCKET"):                      # 리눅스 소켓 접속 시에만
        params["unix_socket"] = os.environ["DB_SOCKET"]
    return params
