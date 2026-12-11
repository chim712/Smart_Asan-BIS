import { memo, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { laneOffsets, offsetPolyline, pathD, pointAt } from './geom.js'
import { latLngToWorld } from './realtime.js'

const ICON_ZOOM = 0.03 // 이보다 확대하면 차량을 아이콘으로, 아니면 점으로 (100px ≈ 3.3km)
const ICON_SCALE = 1.3 // 아이콘 모드 크기 배율(원·그림·화살표·글자)

// 저작권 표기 (좌측 상단). 표기 주체는 필요하면 여기서 바꾼다.
const COPYRIGHT_HOLDER = 'Smart Asan BIS by ch.im'
const COPYRIGHT_YEAR = 2026

const MIN_K = 0.005 // px per m
// 확대 단계: 1단계 = MIN_K, 한 단계마다 2배. 11단계 = MAX_K (100px ≈ 20m)
const MAX_LEVEL = 11
const MAX_K = MIN_K * 2 ** (MAX_LEVEL - 1)
const ALL_STOPS_LEVEL = 7 // 이 단계부터 모든 정류소 점 (100px ≈ 310m)
const ALL_STOP_LABELS_LEVEL = 9 // 이 단계부터 모든 정류소 이름 (100px ≈ 80m)

const levelOf = (k) => 1 + Math.log2(k / MIN_K)
const kOf = (level) => MIN_K * 2 ** (level - 1)

function fitView(bbox, w, h) {
  const pad = 24
  const k = Math.min((w - pad * 2) / (bbox.maxX - bbox.minX), (h - pad * 2) / (bbox.maxY - bbox.minY))
  return { cx: (bbox.minX + bbox.maxX) / 2, cy: (bbox.minY + bbox.maxY) / 2, k }
}

// 전체 망 (선택과 무관하게 그대로라 확대·이동 때 다시 그리지 않는다)
const BaseLayer = memo(function BaseLayer({ segments, maxTrips, dim }) {
  return (
    <g className="base" fill="none" strokeLinecap="round" strokeLinejoin="round">
      {segments.map((s) => (
        <path
          key={s.i}
          d={s.d}
          stroke={dim ? 'var(--base-dim)' : 'var(--base)'}
          strokeWidth={dim ? 0.8 : 0.56 + Math.sqrt(s.trips / maxTrips) * 3.2}
          vectorEffect="non-scaling-stroke"
        />
      ))}
    </g>
  )
})

// 손가락 입력 기기면 판정 선을 더 굵게 (얇은 도로를 손가락으로 누르기 어렵다)
const COARSE = typeof matchMedia === 'function' && matchMedia('(pointer: coarse)').matches
const HIT_WIDTH = COARSE ? 24 : 12
const TAP_SLOP = COARSE ? 10 : 4 // 이보다 적게 움직이면 끌기가 아니라 클릭(탭)

// 마우스 판정용 넓은 투명 선
const HitLayer = memo(function HitLayer({ segments }) {
  return (
    <g className="hit" fill="none" stroke="transparent">
      {segments.map((s) => (
        <path key={s.i} data-i={s.i} d={s.d} strokeWidth={HIT_WIDTH} vectorEffect="non-scaling-stroke" />
      ))}
    </g>
  )
})

// 클릭한 지점 아래의 구간들(상·하행이 몇 m 떨어져 겹치므로 여러 개일 수 있다)
function segmentsAt(x, y) {
  const out = []
  for (const el of document.elementsFromPoint(x, y)) {
    const i = el.getAttribute?.('data-i')
    if (i != null && !out.includes(+i)) out.push(+i)
  }
  return out
}

// lanes: Map<segIdx, [{key,color,width}]> → 평행선 path 목록
function buildLanePaths(segments, lanes, k) {
  const out = []
  for (const [si, list] of lanes) {
    const s = segments[si]
    const offs = laneOffsets(list.map((l) => l.width))
    list.forEach((l, j) => {
      out.push({ id: `${si}:${l.key}`, d: pathD(offsetPolyline(s.pts, offs[j] / k)), color: l.color, width: l.width })
    })
  }
  return out
}

function laneOffsetWorld(segments, lanes, si, key, k) {
  const list = lanes.get(si)
  if (!list) return 0
  const offs = laneOffsets(list.map((l) => l.width))
  const j = list.findIndex((l) => l.key === key)
  return j < 0 ? 0 : offs[j] / k
}

// 차량 위치(월드 좌표). 노선 위 위치는 (segment_id, offset_m)을 그 노선의 평행선 위에 놓고,
// 경로 이탈(GPS 위치 오류)이거나 구간을 못 찾으면 위경도를 그대로 쓴다.
function vehiclePoint(data, t, lanes, k) {
  const v = t.v
  const si = v.segment_id != null ? data.segById.get(v.segment_id) : undefined
  if (v.state !== 'off_route' && si !== undefined && v.offset_m != null) {
    const s = data.segments[si]
    const off = laneOffsetWorld(data.segments, lanes, si, t.laneKey, k)
    const r = Math.min(1, Math.max(0, v.offset_m / Math.max(1, s.len)))
    return { ...pointAt(off ? offsetPolyline(s.pts, off) : s.pts, r), onLine: true }
  }
  if (v.lat == null || v.lng == null) return null
  return { ...latLngToWorld(v.lat, v.lng, data.manifest.origin), ux: 0, uy: 0, onLine: false }
}

const VehicleLayer = memo(function VehicleLayer({ marks, px, iconMode }) {
  return (
    <g className="vehicles">
      {marks.map(({ key, x, y, ux, uy, onLine, color, v, routeName }) => {
        const off = v.state === 'off_route'
        const moving = onLine && (v.state === 'running' || v.state === 'at_stop')
        const u = (iconMode ? ICON_SCALE : 1) * px // 한 단위(px)
        const r = (iconMode ? 13 : 5.5) * u
        const tip = r + 5 * u
        const arrow = moving && (ux || uy) ? (
          <path
            d={pathD([
              [x + ux * tip, y + uy * tip],
              [x + ux * (r - 1 * u) - uy * 4 * u, y + uy * (r - 1 * u) + ux * 4 * u],
              [x + ux * (r - 1 * u) + uy * 4 * u, y + uy * (r - 1 * u) - ux * 4 * u],
            ]) + 'Z'}
            fill={color}
          />
        ) : null
        return (
          <g key={key} data-v={key} opacity={v.stale ? 0.55 : 1} style={{ cursor: 'pointer' }}>
            {arrow}
            {/* 점 모드: 원 하나. 아이콘 모드: 배경 원 → 아이콘 → 테두리 원(아이콘이 테두리를 덮지 않게) */}
            <circle cx={x} cy={y} r={r} fill={iconMode ? '#fff' : color}
              stroke={iconMode ? 'none' : off ? '#e03131' : '#fff'}
              strokeWidth={1.5} strokeDasharray={!iconMode && off ? '3 2' : undefined}
              vectorEffect="non-scaling-stroke" />
            {iconMode && v.icon_url && (
              <image href={v.icon_url} x={x - 9.5 * u} y={y - 9.5 * u} width={19 * u} height={19 * u}
                preserveAspectRatio="xMidYMid meet" />
            )}
            {iconMode && !v.icon_url && (
              <text x={x} y={y + 4 * u} fontSize={11 * u} textAnchor="middle" fill={color} fontWeight="700">B</text>
            )}
            {iconMode && (
              <circle cx={x} cy={y} r={r} fill="none" stroke={off ? '#e03131' : color}
                strokeWidth={2.5 * ICON_SCALE} strokeDasharray={off ? '9 6' : undefined}
                vectorEffect="non-scaling-stroke" />
            )}
            {iconMode && (
              <text className="vlabel" x={x} y={y - r - 4 * u} fontSize={11 * u} textAnchor="middle">{routeName}</text>
            )}
          </g>
        )
      })}
    </g>
  )
})

export default function MapView({
  data, groupLaneMap, routeSel, nodeMarks, showNodes, onHover, vehicles = [], picked = null, onPick, children,
}) {
  const wrapRef = useRef(null)
  const svgRef = useRef(null)
  const [size, setSize] = useState({ w: 800, h: 600 })
  const [view, setView] = useState(null)
  const drag = useRef(null)

  useEffect(() => {
    const el = wrapRef.current
    const ro = new ResizeObserver(([e]) => {
      const { width, height } = e.contentRect
      setSize({ w: Math.max(100, width), h: Math.max(100, height) })
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  useEffect(() => {
    setView((v) => v || fitView(data.bbox, size.w, size.h))
  }, [data, size])

  const zoomAt = useCallback((factor, sx, sy) => {
    setView((v) => {
      if (!v) return v
      const k = Math.min(MAX_K, Math.max(MIN_K, v.k * factor))
      const wx = v.cx + (sx - size.w / 2) / v.k
      const wy = v.cy + (sy - size.h / 2) / v.k
      return { k, cx: wx - (sx - size.w / 2) / k, cy: wy - (sy - size.h / 2) / k }
    })
  }, [size])

  // 화면 가운데를 기준으로 특정 단계로 (+/− 버튼은 다음 정수 단계, 슬라이더는 연속)
  const zoomToLevel = useCallback((toLevel) => {
    setView((v) => (v ? { ...v, k: Math.min(MAX_K, Math.max(MIN_K, kOf(toLevel(levelOf(v.k))))) } : v))
  }, [])

  useEffect(() => {
    const el = svgRef.current
    if (!el) return undefined // 첫 렌더(view 계산 전)에는 svg가 없다
    const onWheel = (e) => {
      e.preventDefault()
      const r = el.getBoundingClientRect()
      zoomAt(Math.exp(-e.deltaY * 0.0015), e.clientX - r.left, e.clientY - r.top)
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
  }, [zoomAt, view != null])

  // 포인터 여러 개 추적: 1개 = 끌어서 이동, 2개 = 핀치 확대·축소(+두 손가락 이동).
  // 거의 움직이지 않고 뗀 1개 포인터는 클릭(탭)으로 본다.
  const pointers = useRef(new Map()) // pointerId → {x, y} (svg 기준 좌표)
  const localXY = (e) => {
    const r = svgRef.current.getBoundingClientRect()
    return { x: e.clientX - r.left, y: e.clientY - r.top }
  }

  const onPointerDown = (e) => {
    if (e.pointerType === 'mouse' && e.button !== 0) return
    try {
      e.currentTarget.setPointerCapture(e.pointerId)
    } catch {
      // 이미 끝난 포인터 등: 캡처 없이도 svg 안에서는 동작한다
    }
    pointers.current.set(e.pointerId, localXY(e))
    if (pointers.current.size === 1) {
      drag.current = { sx: e.clientX, sy: e.clientY, moved: false }
    } else if (drag.current) {
      drag.current.moved = true // 두 번째 손가락이 닿으면 클릭이 아니다
    }
    onHover(null)
  }
  const onPointerMove = (e) => {
    const ps = pointers.current
    if (ps.has(e.pointerId)) {
      const dg = drag.current
      if (dg && !dg.moved && Math.hypot(e.clientX - dg.sx, e.clientY - dg.sy) > TAP_SLOP) dg.moved = true
      const before = [...ps.values()]
      ps.set(e.pointerId, localXY(e))
      const after = [...ps.values()]
      if (after.length === 1) {
        const dx = after[0].x - before[0].x
        const dy = after[0].y - before[0].y
        if (dg?.moved) setView((v) => ({ ...v, cx: v.cx - dx / v.k, cy: v.cy - dy / v.k }))
      } else {
        // 앞의 두 손가락: 이전 중점의 월드 좌표가 새 중점으로 오고, 거리 비만큼 확대
        const [a0, b0] = before
        const [a1, b1] = after
        const m0 = { x: (a0.x + b0.x) / 2, y: (a0.y + b0.y) / 2 }
        const m1 = { x: (a1.x + b1.x) / 2, y: (a1.y + b1.y) / 2 }
        const f = Math.hypot(a1.x - b1.x, a1.y - b1.y) / Math.max(1, Math.hypot(a0.x - b0.x, a0.y - b0.y))
        setView((v) => {
          const k = Math.min(MAX_K, Math.max(MIN_K, v.k * f))
          const wx = v.cx + (m0.x - size.w / 2) / v.k
          const wy = v.cy + (m0.y - size.h / 2) / v.k
          return { k, cx: wx - (m1.x - size.w / 2) / k, cy: wy - (m1.y - size.h / 2) / k }
        })
      }
      return
    }
    if (e.pointerType !== 'mouse') return
    const vk = e.target.closest?.('[data-v]')?.getAttribute('data-v')
    if (vk) {
      onHover({ veh: vk, x: e.clientX, y: e.clientY })
      return
    }
    const i = e.target.getAttribute?.('data-i')
    onHover(i == null ? null : { i: +i, x: e.clientX, y: e.clientY })
  }
  const onPointerUp = (e) => {
    const ps = pointers.current
    if (!ps.has(e.pointerId)) return
    ps.delete(e.pointerId)
    const dg = drag.current
    if (ps.size > 0) return
    drag.current = null
    if (!dg || dg.moved || e.type === 'pointercancel') return
    // 클릭(탭): 차량이면 차량 정보, 도로면 그 지점의 구간 목록, 빈 곳이면 닫기
    const hits = document.elementsFromPoint(e.clientX, e.clientY)
    const vk = hits.map((el) => el.closest?.('[data-v]')).find(Boolean)?.getAttribute('data-v')
    if (vk) {
      onHover({ veh: vk, x: e.clientX, y: e.clientY })
      return
    }
    const segs = segmentsAt(e.clientX, e.clientY)
    onPick(segs.length ? segs : null)
  }

  // 확대 단계를 양자화해 평행선·화살표 재계산 횟수를 줄인다
  const kq = view ? Math.pow(2, Math.round(Math.log2(view.k) * 4) / 4) : 1

  const groupPaths = useMemo(() => buildLanePaths(data.segments, groupLaneMap, kq), [data, groupLaneMap, kq])
  const routePaths = useMemo(() => buildLanePaths(data.segments, routeSel.lanes, kq), [data, routeSel, kq])

  const arrows = useMemo(() => {
    const out = []
    const size = 9 / kq
    for (const { ri, color, name } of routeSel.visible) {
      for (const si of data.routes[ri].segs) {
        const s = data.segments[si]
        if (s.len * kq < 70) continue
        const off = laneOffsetWorld(data.segments, routeSel.lanes, si, name, kq)
        const p = pointAt(off ? offsetPolyline(s.pts, off) : s.pts, 0.5)
        const { x, y, ux, uy } = p
        const pts = [
          [x + ux * size, y + uy * size],
          [x - ux * size * 0.6 - uy * size * 0.6, y - uy * size * 0.6 + ux * size * 0.6],
          [x - ux * size * 0.6 + uy * size * 0.6, y - uy * size * 0.6 - ux * size * 0.6],
        ]
        out.push({ id: `${ri}:${si}`, d: pathD(pts) + 'Z', color })
      }
    }
    return out
  }, [data, routeSel, kq])

  const stopMarks = useMemo(() => {
    const seen = new Map()
    for (const { ri, color } of routeSel.visible) {
      const st = data.routes[ri].stops
      st.forEach(([stopIdx], k) => {
        const end = k === 0 || k === st.length - 1
        const prev = seen.get(stopIdx)
        if (!prev || (end && !prev.end)) seen.set(stopIdx, { stopIdx, color, end })
      })
    }
    return [...seen.values()]
  }, [data, routeSel])

  const vehMarks = useMemo(() => {
    const out = []
    for (const t of vehicles) {
      const p = vehiclePoint(data, t, t.mode === 'route' ? routeSel.lanes : groupLaneMap, kq)
      if (p) out.push({ ...t, ...p })
    }
    return out
  }, [data, vehicles, routeSel, groupLaneMap, kq])

  if (!view) return <div className="map" ref={wrapRef} />

  const vb = [view.cx - size.w / 2 / view.k, view.cy - size.h / 2 / view.k, size.w / view.k, size.h / view.k]
  const anySel = groupLaneMap.size > 0 || routeSel.lanes.size > 0
  const showStops = view.k > 0.05 // 100px ≈ 2km보다 확대하면 중간 정류소까지
  const showLabels = view.k > 0.35
  const px = 1 / view.k
  const level = levelOf(view.k)
  // 높은 단계에서는 선택과 무관하게 화면 안의 모든 정류소를 보여 준다(선택 노선 정류소는 그 위에 다시 그림)
  const allStops = level >= ALL_STOPS_LEVEL - 1e-6
    ? data.stops.filter((s) => s.x >= vb[0] - 50 && s.x <= vb[0] + vb[2] + 50 && s.y >= vb[1] - 50 && s.y <= vb[1] + vb[3] + 50)
    : []
  const markedStops = new Set(stopMarks.map((m) => m.stopIdx))

  return (
    <div className="map" ref={wrapRef}>
      <svg
        ref={svgRef}
        width={size.w}
        height={size.h}
        viewBox={vb.join(' ')}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onPointerLeave={(e) => e.pointerType === 'mouse' && onHover(null)}
        onDoubleClick={() => setView(fitView(data.bbox, size.w, size.h))}
      >
        <BaseLayer segments={data.segments} maxTrips={data.maxTrips} dim={anySel} />
        {picked && (
          <g className="picked" fill="none" strokeLinecap="round" strokeLinejoin="round">
            {picked.map((si) => (
              <path key={si} d={data.segments[si].d} strokeWidth={14} vectorEffect="non-scaling-stroke" />
            ))}
          </g>
        )}
        <g fill="none" strokeLinecap="round" strokeLinejoin="round" opacity={routeSel.lanes.size ? 0.35 : 1}>
          {groupPaths.map((p) => (
            <path key={p.id} d={p.d} stroke={p.color} strokeWidth={p.width} vectorEffect="non-scaling-stroke" />
          ))}
        </g>
        <g fill="none" strokeLinecap="round" strokeLinejoin="round">
          {routePaths.map((p) => (
            <path key={p.id} d={p.d} stroke={p.color} strokeWidth={p.width} vectorEffect="non-scaling-stroke" />
          ))}
        </g>
        <g>
          {arrows.map((a) => (
            <path key={a.id} d={a.d} fill="#fff" stroke={a.color} strokeWidth={1.5} vectorEffect="non-scaling-stroke" />
          ))}
        </g>
        {showNodes && (
          <g>
            {nodeMarks.merge.map((ni) => {
              const n = data.nodes[ni]
              return <rect key={`m${ni}`} x={n.x - 3 * px} y={n.y - 3 * px} width={6 * px} height={6 * px}
                fill="var(--merge)" stroke="#fff" strokeWidth={1} vectorEffect="non-scaling-stroke" />
            })}
            {nodeMarks.branch.map((ni) => {
              const n = data.nodes[ni]
              return <circle key={`b${ni}`} cx={n.x} cy={n.y} r={3.5 * px}
                fill="var(--branch)" stroke="#fff" strokeWidth={1} vectorEffect="non-scaling-stroke" />
            })}
          </g>
        )}
        {allStops.length > 0 && (
          <g className="all-stops">
            {allStops.map((s) => (
              <circle key={s.id} cx={s.x} cy={s.y} r={2.6 * px} vectorEffect="non-scaling-stroke" />
            ))}
          </g>
        )}
        {level >= ALL_STOP_LABELS_LEVEL - 1e-6 && (
          <g className="labels all-stop-labels" fontSize={10 * px}>
            {allStops.filter((s) => !(showLabels && markedStops.has(s.i))).map((s) => (
              <text key={s.id} x={s.x + 5 * px} y={s.y + 3.5 * px}>{s.name}</text>
            ))}
          </g>
        )}
        <g>
          {stopMarks.filter((m) => m.end || showStops).map(({ stopIdx, color, end }) => {
            const s = data.stops[stopIdx]
            return <circle key={stopIdx} cx={s.x} cy={s.y} r={(end ? 5.5 : 3) * px}
              fill={end ? color : '#fff'} stroke={color} strokeWidth={1.5} vectorEffect="non-scaling-stroke" />
          })}
        </g>
        {showLabels && (
          <g className="labels" fontSize={11 * px}>
            {stopMarks.map(({ stopIdx }) => {
              const s = data.stops[stopIdx]
              return <text key={stopIdx} x={s.x + 7 * px} y={s.y + 4 * px}>{s.name}</text>
            })}
          </g>
        )}
        <HitLayer segments={data.segments} />
        <VehicleLayer marks={vehMarks} px={px} iconMode={view.k >= ICON_ZOOM} />
      </svg>
      <div className="zoom">
        <button onClick={() => zoomToLevel((l) => Math.floor(l + 1e-6) + 1)} aria-label="확대"
          disabled={level >= MAX_LEVEL - 1e-6}>+</button>
        <div className="zoom-track" title={`확대 ${Math.round(level)}단계 / ${MAX_LEVEL}`}>
          <input type="range" min={1} max={MAX_LEVEL} step={0.05} value={level} aria-label="확대 단계"
            aria-valuetext={`${Math.round(level)}단계`}
            onChange={(e) => zoomToLevel(() => +e.target.value)} />
          {/* 정류소가 모두 보이기 시작하는 단계 표시 */}
          <span className="zoom-tick" style={{ '--f': (ALL_STOPS_LEVEL - 1) / (MAX_LEVEL - 1) }}
            title={`${ALL_STOPS_LEVEL}단계부터 모든 정류소`} />
        </div>
        <button onClick={() => zoomToLevel((l) => Math.ceil(l - 1e-6) - 1)} aria-label="축소"
          disabled={level <= 1 + 1e-6}>−</button>
        <div className={`zoom-level ${level >= ALL_STOPS_LEVEL - 1e-6 ? 'stops' : ''}`}
          title={level >= ALL_STOPS_LEVEL - 1e-6 ? '모든 정류소 표시 중' : `${ALL_STOPS_LEVEL}단계부터 모든 정류소`}>
          {Math.round(level)}단계
        </div>
        <button onClick={() => setView(fitView(data.bbox, size.w, size.h))} aria-label="전체 보기">⤢</button>
      </div>
      <div className="scale">{scaleLabel(view.k)}</div>
      {children}
      <div className="notice" role="note">
        <div className="notice-copy">© {COPYRIGHT_YEAR} {COPYRIGHT_HOLDER}. All rights reserved.</div>
        <div>개발 중인 버전입니다. 무단 복제·재배포를 금합니다.</div>
        <div className="notice-src">버스 정보 출처: 아산시 버스정보시스템 · 데이터 {data.manifest.source_crawled_at?.slice(0, 10)}</div>
      </div>
    </div>
  )
}

function scaleLabel(k) {
  const m = 100 / k
  return m >= 1000 ? `100px ≈ ${(m / 1000).toFixed(1)}km` : `100px ≈ ${Math.round(m)}m`
}
