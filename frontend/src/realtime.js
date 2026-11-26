// 실시간 차량 위치: 백엔드 SSE(/api/realtime/stream)를 구독한다.
// 백엔드는 구독 중인 노선만 폴링하므로, 화면에서 보고 있는 노선만 구독한다.
import { useEffect, useMemo, useState } from 'react'

export const STATE_LABEL = {
  running: '운행 중',
  at_stop: '정류소 정차',
  origin_wait: '기점 대기',
  terminal_wait: '종점 대기',
  off_route: 'GPS 위치 오류',
  unknown: '위치 모름',
}

const RETRY_MIN_MS = 2000
const RETRY_MAX_MS = 30000
const SILENCE_MS = 50000 // 이만큼 아무 이벤트도 없으면 끊긴 것으로 본다

// routeIds가 바뀌면 다시 연결한다. 반환: { routes: Map<route_id, 응답>, status, updatedAt }
export function useRealtime(routeIds, enabled) {
  const key = enabled ? [...new Set(routeIds)].sort().join(',') : ''
  const [state, setState] = useState({ routes: new Map(), status: 'off', updatedAt: null })

  useEffect(() => {
    if (!key) {
      setState({ routes: new Map(), status: 'off', updatedAt: null })
      return undefined
    }
    let es = null
    let closed = false
    let retry = null
    let watchdog = null
    let delay = RETRY_MIN_MS

    // EventSource는 네트워크가 끊기면 스스로 다시 붙지만, HTTP 오류(백엔드가 내려가 프록시가 502·504를
    // 돌려준 경우)를 받으면 영구히 멈춘다. 그래서 오류·무응답이면 직접 닫고 다시 연다.
    const reconnect = () => {
      if (closed) return
      if (es) es.close()
      clearTimeout(watchdog)
      setState((s) => ({ ...s, status: 'error' }))
      retry = setTimeout(connect, delay)
      delay = Math.min(delay * 2, RETRY_MAX_MS)
    }
    const alive = () => {
      clearTimeout(watchdog)
      watchdog = setTimeout(reconnect, SILENCE_MS) // 서버는 20초마다 ping을 보낸다
    }
    const connect = () => {
      if (closed) return
      setState((s) => ({ ...s, status: 'connecting' }))
      es = new EventSource(`/api/realtime/stream?routes=${encodeURIComponent(key)}`)
      es.onopen = () => {
        delay = RETRY_MIN_MS
        alive()
        setState((s) => ({ ...s, status: 'open' }))
      }
      es.onerror = reconnect
      es.addEventListener('ping', alive)
      es.addEventListener('route', (e) => {
        alive()
        const d = JSON.parse(e.data)
        setState((s) => {
          const routes = new Map(s.routes)
          routes.set(d.route_id, d)
          return { routes, status: 'open', updatedAt: Date.now() }
        })
      })
    }
    // 선택을 빠르게 바꿀 때 연결을 여러 번 열지 않도록 잠깐 기다린다
    retry = setTimeout(connect, 300)
    return () => {
      closed = true
      clearTimeout(retry)
      clearTimeout(watchdog)
      if (es) es.close()
    }
  }, [key])

  // 구독에서 빠진 노선은 지운다
  const routes = useMemo(() => {
    const want = new Set(key ? key.split(',') : [])
    return new Map([...state.routes].filter(([rid]) => want.has(rid)))
  }, [state.routes, key])
  return { ...state, routes }
}

// 평면 좌표(export와 같은 core.geo.xy 기준) — SVG는 y를 뒤집는다
const KX = 111320 * Math.cos((36.78 * Math.PI) / 180)
const KY = 110574
export function latLngToWorld(lat, lng, origin) {
  return { x: (lng - origin.lng) * KX, y: -(lat - origin.lat) * KY }
}

export function hhmm(iso) {
  return iso ? iso.slice(11, 16) : '—'
}
