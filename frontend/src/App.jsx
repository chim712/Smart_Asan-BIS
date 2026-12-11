import { useEffect, useMemo, useState } from 'react'
import { loadData } from './data.js'
import MapView from './MapView.jsx'
import { STATE_LABEL, hhmm, useRealtime } from './realtime.js'
import SegmentPanel from './SegmentPanel.jsx'
import Sidebar from './Sidebar.jsx'
import {
  PREVIEW_COLOR, groupLanes, groupRoutes, routeColor, routeLanes, strandLanes, subgraph,
} from './selection.js'

// 실시간 구독 상한(방향 수). 권역을 여러 개 고르면 시청 호출이 그만큼 늘어나므로 막아 둔다.
export const LIVE_MAX_ROUTES = 60

// URL 해시 ↔ 선택 상태 (#g=4,6&k=20,21&r=450,430&p=1&n=0&v=0&t=r&s=1)
function readHash() {
  const q = new URLSearchParams(location.hash.slice(1))
  const list = (k) => (q.get(k) ? q.get(k).split(',').filter(Boolean) : [])
  return {
    groups: list('g'),
    names: list('r'),
    strands: list('k').map(Number).filter((x) => Number.isFinite(x)), // 선택한 가닥 id
    excludePublic: q.get('p') === '1',
    showNodes: q.get('n') !== '0',
    live: q.get('v') !== '0',
    tab: q.get('t') === 'r' ? 'route' : 'group', // 우측 탭: 계열·가닥 / 노선 조회
    byStrand: q.get('s') === '1', // 권역 노선 목록을 가닥별로 묶기
  }
}

function writeHash(s) {
  const q = new URLSearchParams()
  if (s.groups.length) q.set('g', s.groups.join(','))
  if (s.strands.length) q.set('k', s.strands.join(','))
  if (s.names.length) q.set('r', s.names.join(','))
  if (s.excludePublic) q.set('p', '1')
  if (!s.showNodes) q.set('n', '0')
  if (!s.live) q.set('v', '0')
  if (s.tab === 'route') q.set('t', 'r')
  if (s.byStrand) q.set('s', '1')
  const h = q.toString().replace(/%2C/g, ',')
  history.replaceState(null, '', h ? `#${h}` : location.pathname + location.search)
}

export default function App() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [sel, setSel] = useState(readHash)
  const [hidden, setHidden] = useState(() => new Set()) // 숨긴 방향(route 인덱스)
  const [hover, setHover] = useState(null)
  const [preview, setPreview] = useState(null) // 권역 노선 목록에서 마우스를 올린 노선명
  const [picked, setPicked] = useState(null) // 클릭한 도로 구간 인덱스 목록

  useEffect(() => {
    if (!picked) return undefined
    const onKey = (e) => e.key === 'Escape' && setPicked(null)
    addEventListener('keydown', onKey)
    return () => removeEventListener('keydown', onKey)
  }, [picked])

  useEffect(() => {
    loadData().then(setData).catch((e) => setError(String(e)))
  }, [])

  useEffect(() => writeHash(sel), [sel])

  const names = useMemo(() => (data ? sel.names.filter((n) => data.byName.has(n)) : []), [data, sel.names])

  const groupLaneMap = useMemo(
    () => (data ? groupLanes(data, sel.groups, sel.excludePublic) : new Map()),
    [data, sel.groups, sel.excludePublic],
  )
  const strandIds = useMemo(
    () => (data ? sel.strands.filter((id) => data.strandById.has(id)) : []),
    [data, sel.strands],
  )
  const strandSel = useMemo(
    () => (data ? strandLanes(data, strandIds, sel.excludePublic) : { lanes: new Map(), routes: [] }),
    [data, strandIds, sel.excludePublic],
  )
  // 가운데 층: 가닥을 골랐으면 가닥별 색, 아니면 권역별 색
  const midLanes = strandSel.lanes.size ? strandSel.lanes : groupLaneMap
  const routeSel = useMemo(
    () => (data ? routeLanes(data, names, hidden) : { lanes: new Map(), visible: [] }),
    [data, names, hidden],
  )
  // 지도에 그리는 노선 = 선택 노선 + 미리보기(선택되지 않은 노선 위에 마우스를 올렸을 때만)
  const drawSel = useMemo(() => {
    if (!data || !preview || names.includes(preview) || !data.byName.has(preview)) return routeSel
    return routeLanes(data, [...names, preview], hidden, (n, k) => (n === preview ? PREVIEW_COLOR : routeColor(k)))
  }, [data, routeSel, names, preview, hidden])
  // 분기·합류 표시와 요약은 노선 → 가닥 → 권역 순으로 고른 것 기준 (미리보기 제외)
  const focus = routeSel.lanes.size ? routeSel.lanes : midLanes
  const graph = useMemo(() => (data ? subgraph(data, [...focus.keys()]) : null), [data, focus])
  const groupRouteIdx = useMemo(
    () => (data ? groupRoutes(data, sel.groups, sel.excludePublic) : []),
    [data, sel.groups, sel.excludePublic],
  )

  // 실시간 구독 대상: 노선을 골랐으면 그 노선(보이는 방향), 아니면 고른 권역의 노선
  const liveTargets = useMemo(() => {
    if (!data) return []
    if (routeSel.visible.length) {
      return routeSel.visible.map(({ ri, color, name }) => ({ ri, color, laneKey: name, mode: 'route' }))
    }
    if (strandSel.routes.length) {
      return strandSel.routes.map(({ ri, color, key }) => ({ ri, color, laneKey: key, mode: 'group' }))
    }
    return groupRouteIdx.map((ri) => {
      const r = data.routes[ri]
      return { ri, color: data.groupByCode[r.group]?.color || '#555', laneKey: r.group, mode: 'group' }
    })
  }, [data, routeSel, strandSel, groupRouteIdx])
  const liveOver = liveTargets.length > LIVE_MAX_ROUTES
  const rt = useRealtime(
    liveTargets.map((t) => data.routes[t.ri].route_id),
    sel.live && liveTargets.length > 0 && !liveOver,
  )
  const vehicles = useMemo(() => {
    const out = []
    for (const t of liveTargets) {
      const r = data.routes[t.ri]
      const resp = rt.routes.get(r.route_id)
      if (!resp) continue
      for (const v of resp.vehicles) {
        out.push({ ...t, key: `${r.route_id}|${v.veh_id}`, v, routeName: r.name, routeEd: r.ed })
      }
    }
    return out
  }, [data, liveTargets, rt.routes])

  if (error) {
    return (
      <div className="message">
        <p>데이터를 불러오지 못했습니다: {error}</p>
        <p>프로젝트 루트에서 <code>python -m core.web.export</code>를 먼저 실행하세요.</p>
      </div>
    )
  }
  if (!data) return <div className="message">노선망을 불러오는 중…</div>

  return (
    <div className="app">
      <MapView
        data={data}
        groupLaneMap={midLanes}
        routeSel={drawSel}
        nodeMarks={graph}
        showNodes={sel.showNodes && focus.size > 0}
        onHover={setHover}
        vehicles={vehicles}
        picked={picked}
        onPick={setPicked}
      >
        {picked && (
          <SegmentPanel
            data={data}
            segs={picked}
            names={names}
            onToggleName={(n) =>
              setSel((s) => ({ ...s, names: s.names.includes(n) ? s.names.filter((x) => x !== n) : [...s.names, n] }))}
            onAddNames={(ns) => setSel((s) => ({ ...s, names: [...s.names, ...ns.filter((n) => !s.names.includes(n))] }))}
            onClose={() => setPicked(null)}
          />
        )}
      </MapView>
      <Sidebar
        data={data}
        sel={sel}
        setSel={setSel}
        names={names}
        hidden={hidden}
        setHidden={setHidden}
        graph={graph}
        groupRouteIdx={groupRouteIdx}
        routeSel={routeSel}
        strandIds={strandIds}
        strandSel={strandSel}
        setPreview={setPreview}
        live={{ rt, targets: liveTargets, over: liveOver, vehicles }}
      />
      {hover && hover.veh == null && <Tooltip data={data} hover={hover} />}
      {hover && hover.veh != null && <VehicleTooltip hover={hover} vehicles={vehicles} rt={rt} />}
    </div>
  )
}

function VehicleTooltip({ hover, vehicles, rt }) {
  const t = vehicles.find((x) => x.key === hover.veh)
  if (!t) return null
  const v = t.v
  const resp = rt.routes.get(t.key.split('|')[0])
  const left = Math.min(hover.x + 14, window.innerWidth - 360)
  const top = Math.min(hover.y + 14, window.innerHeight - 190)
  const offRoute = v.state === 'off_route'
  return (
    <div className="tooltip vtip" style={{ left, top }}>
      {/* icon_url은 백엔드가 고른다: 차종 아이콘 → common_{도색}.png → null(아이콘 파일이 하나도 없을 때만) */}
      {v.icon_url && <img className="vtip-icon" src={v.icon_url} alt={v.model_name || '버스'} />}
      <div className="vtip-body">
      <div className="tt-head">
        <span className="dot" style={{ background: t.color }} /> {t.routeName} <span className="muted">{t.routeEd} 방면</span>
      </div>
      <div className={offRoute ? 'warn' : ''}>
        {STATE_LABEL[v.state] || v.state}
        {v.stop_name && <> · {v.stop_name}</>}
        {v.stale && <span className="muted"> · 위치 갱신 지연</span>}
      </div>
      <div className="muted">
        {v.plate_no || v.veh_id}
        {v.company && <> · {v.company}</>}
      </div>
      <div className="muted">
        {v.model_name || '차종 미등록'}
        {v.low_floor && <> · 저상</>}
      </div>
      <div className="muted small">
        수신 {hhmm(resp?.fetched_at)}
        {resp?.stale && ' · 갱신 실패(이전 정보)'}
      </div>
      </div>
    </div>
  )
}

function Tooltip({ data, hover }) {
  const s = data.segments[hover.i]
  const byName = new Map()
  for (const ri of s.routes) {
    const r = data.routes[ri]
    if (!byName.has(r.name)) byName.set(r.name, r)
  }
  const list = [...byName.values()]
  const shown = list.slice(0, 12)
  const left = Math.min(hover.x + 14, window.innerWidth - 260)
  const top = Math.min(hover.y + 14, window.innerHeight - 60 - shown.length * 18)
  return (
    <div className="tooltip" style={{ left, top }}>
      <div className="tt-head">
        평일 {s.trips}회 · {s.len >= 1000 ? `${(s.len / 1000).toFixed(2)}km` : `${s.len}m`} · 노선 {list.length}개
      </div>
      {shown.map((r) => (
        <div key={r.route_id} className="tt-row">
          <span className="dot" style={{ background: data.groupByCode[r.group]?.color }} />
          <b>{r.name}</b> <span className="muted">{r.st} → {r.ed}</span>
        </div>
      ))}
      {list.length > shown.length && <div className="muted">외 {list.length - shown.length}개</div>}
      <div className="muted small tt-foot">클릭하면 노선별 운행횟수 목록</div>
    </div>
  )
}
