"""시청 위치 API 비동기 클라이언트 (backend/realtime/client.py).

인터페이스: `async def fetch(route_id) -> list[dict]`, 실패 시 예외. LocationHub는 어느 클라이언트인지
모른다(재생 클라이언트·시험용 가짜 클라이언트도 같은 인터페이스).
호출 방식(엔드포인트, 파라미터, 응답 정리)은 analysis/record_realtime.py와 같다.
이 클라이언트는 LocationHub의 폴러에서만 부른다. 요청 처리 코드에서 직접 부르지 않는다.
"""
from __future__ import annotations

import httpx

BASE = "https://bus.asan.go.kr/mobile/traffic/"
ENDPOINT = "searchBusRealLocationDetail"
# 헤더는 core.config.bis_headers(page="line", tool="realtime")로 만들어 넘긴다(ASANBIS_UA_MODE 참고).


def compact(record: dict) -> dict:
    """빈 문자열/0/None 필드를 버리고 문자열 양끝 공백을 제거한다(record_realtime.compact와 같음)."""
    out = {}
    for key, value in record.items():
        if isinstance(value, str):
            value = value.strip()
        if value in ("", 0, None):
            continue
        out[key] = value
    return out


class AsanLocationClient:
    def __init__(self, headers: dict[str, str], timeout: float = 10.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.headers = dict(headers)
        self._http = httpx.AsyncClient(base_url=BASE, headers=self.headers, timeout=timeout,
                                       transport=transport)

    async def fetch(self, route_id: str) -> list[dict]:
        resp = await self._http.post(ENDPOINT, data={"busRouteId": route_id})
        resp.raise_for_status()
        data = resp.json()          # JSON 해석 실패는 예외로 그대로 올린다
        if not isinstance(data, dict):
            raise ValueError(f"예상 밖 응답 형식: {type(data).__name__}")
        return [compact(v) for v in (data.get("busRealLocList") or []) if isinstance(v, dict)]

    async def aclose(self) -> None:
        await self._http.aclose()
