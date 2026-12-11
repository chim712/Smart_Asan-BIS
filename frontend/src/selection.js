// 선택(권역·노선) → 화면에 그릴 강조 줄(lane)과 부분 그래프 요약을 계산한다.

export const ROUTE_COLORS = ['#d6336c', '#1c7ed6', '#2f9e44', '#e8590c', '#7048e8', '#0c8599', '#f59f00', '#5c5f66']

export const PUBLIC_TYPE = '101' // 공영버스

function laneWidth(trips) {
  // 운행횟수 √ 비례 (px)
  return Math.max(1.2, Math.min(5.6, 0.8 + Math.sqrt(trips) * 0.44))
}

// 권역 선택: 구간마다 [{key: 계열, color, trips, width}] (계열 순서대로)
export function groupLanes(data, groups, excludePublic) {
  const lanes = new Map()
  if (!groups.length) return lanes
  const on = new Set(groups)
  for (const s of data.segments) {
    const acc = new Map()
    for (const ri of s.routes) {
      const r = data.routes[ri]
      if (!on.has(r.group) || (excludePublic && r.type === PUBLIC_TYPE)) continue
      acc.set(r.group, (acc.get(r.group) || 0) + r.trips)
    }
    if (!acc.size) continue
    const list = [...acc.entries()]
      .sort((a, b) => data.groupByCode[a[0]].order - data.groupByCode[b[0]].order)
      .map(([g, trips]) => ({ key: g, color: data.groupByCode[g].color, trips, width: laneWidth(trips) }))
    lanes.set(s.i, list)
  }
  return lanes
}

// 권역 선택에 들어가는 노선 인덱스
export function groupRoutes(data, groups, excludePublic) {
  const on = new Set(groups)
  return data.routes
    .filter((r) => on.has(r.group) && !(excludePublic && r.type === PUBLIC_TYPE))
    .map((r) => r.i)
}

export const PREVIEW_COLOR = '#111111'

export function routeColor(k) {
  return ROUTE_COLORS[k % ROUTE_COLORS.length]
}

// 권역 노선 목록: [{group, names: [{name, routes:[route 인덱스], trips, st, ed, isPublic}]}] (계열 순서, 노선명 자연 정렬)
export function groupRouteNames(data, groups, excludePublic) {
  const on = new Set(groups)
  const out = []
  for (const g of data.groups) {
    if (!on.has(g.code)) continue
    const names = []
    for (const name of data.names) {
      const rs = data.byName.get(name).filter((ri) => {
        const r = data.routes[ri]
        return r.group === g.code && !(excludePublic && r.type === PUBLIC_TYPE)
      })
      if (!rs.length) continue
      const lead = data.routes[rs[0]]
      names.push({
        name,
        routes: rs,
        trips: rs.reduce((a, ri) => a + data.routes[ri].trips, 0),
        st: lead.st,
        ed: lead.ed,
        isPublic: rs.every((ri) => data.routes[ri].type === PUBLIC_TYPE),
        // 가닥(strand_id). 방향마다 다를 수 있어 목록으로 둔다.
        strands: [...new Set(rs.map((ri) => data.routes[ri].strand).filter((x) => x != null))],
      })
    }
    // 시내·순환 노선(400, 402 …)을 먼저, 공영(40, 41 …)을 뒤에. 각각 노선명 자연 정렬은 유지한다.
    names.sort((a, b) => a.isPublic - b.isPublic)
    out.push({ group: g, names })
  }
  return out
}

// 노선 선택: 노선명마다 색, 숨긴 방향(route 인덱스) 제외. 구간마다 [{key: 노선명, color, width}]
// colorOf(name, k)로 색을 바꿀 수 있다(미리보기 등).
export function routeLanes(data, names, hidden, colorOf = (_name, k) => routeColor(k)) {
  const lanes = new Map()
  const visible = []
  names.forEach((name, k) => {
    const color = colorOf(name, k)
    for (const ri of data.byName.get(name) || []) {
      if (hidden.has(ri)) continue
      visible.push({ ri, color, name })
      for (const si of data.routes[ri].segs) {
        if (!lanes.has(si)) lanes.set(si, [])
        const list = lanes.get(si)
        if (!list.some((l) => l.key === name)) list.push({ key: name, color, width: 3.2, order: k })
      }
    }
  })
  for (const list of lanes.values()) list.sort((a, b) => a.order - b.order)
  return { lanes, visible }
}

// 강조된 구간 집합의 부분 그래프: 분기(out>1)·합류(in>1) 노드와 요약
export function subgraph(data, segIdx) {
  const outDeg = new Map()
  const inDeg = new Map()
  let length = 0
  for (const si of segIdx) {
    const s = data.segments[si]
    outDeg.set(s.from, (outDeg.get(s.from) || 0) + 1)
    inDeg.set(s.to, (inDeg.get(s.to) || 0) + 1)
    length += s.len
  }
  const branch = [...outDeg].filter(([, v]) => v > 1).map(([n]) => n)
  const merge = [...inDeg].filter(([, v]) => v > 1).map(([n]) => n)
  return { branch, merge, length, segments: segIdx.length }
}

export const NO_STRAND = '가닥 미지정'

// 한 권역의 노선 행 → 가닥 트리. {roots: [node], unassigned: [row]}
// node = {strand, rows, children, count(하위 포함 노선 수), trips(하위 포함)}. 관리자 순서(sort_order)대로,
// 노선이 하나도 없는 가닥(공영 제외 등)은 뺀다. 방향마다 가닥이 다른 노선은 양쪽에 나온다.
export function strandTree(data, groupCode, rows) {
  const nodes = new Map()
  for (const s of data.strands) {
    if (s.rootGroup === groupCode) nodes.set(s.id, { strand: s, rows: [], children: [] })
  }
  const roots = []
  for (const n of nodes.values()) {
    const p = n.strand.parent
    if (p != null && nodes.has(p)) nodes.get(p).children.push(n)
    else roots.push(n)
  }
  const unassigned = []
  for (const row of rows) {
    const ids = row.strands.filter((id) => nodes.has(id))
    if (!ids.length) unassigned.push(row)
    for (const id of ids) nodes.get(id).rows.push(row)
  }
  const byOrder = (a, b) => a.strand.order - b.strand.order || a.strand.id - b.strand.id
  const finish = (list) =>
    list
      .map((n) => {
        n.children = finish(n.children)
        n.count = n.rows.length + n.children.reduce((a, c) => a + c.count, 0)
        n.trips = n.rows.reduce((a, r) => a + r.trips, 0) + n.children.reduce((a, c) => a + c.trips, 0)
        return n
      })
      .filter((n) => n.count > 0)
      .sort(byOrder)
  return { roots: finish(roots), unassigned }
}

// 가닥 선택 색 (노선 선택 색과 겹치지 않게 따로 둔다)
export const STRAND_COLORS = ['#c2255c', '#1971c2', '#2b8a3e', '#d9480f', '#6741d9', '#0b7285', '#e67700', '#495057']

export function strandColor(k) {
  return STRAND_COLORS[k % STRAND_COLORS.length]
}

// 노선의 가닥에서 위로 올라가며 처음 만나는 선택 가닥 id (없으면 null). 상위를 고르면 하위 노선도 들어간다.
function selectedAncestor(data, sid, on) {
  const seen = new Set()
  while (sid != null && !seen.has(sid)) {
    if (on.has(sid)) return sid
    seen.add(sid)
    sid = data.strandById.get(sid)?.parent ?? null
  }
  return null
}

// 가닥 선택: 가닥 하나를 한 줄(운행횟수 합 굵기)로 그린다. 구간마다 [{key: 's<id>', color, trips, width}]
// routes: [{ri, key, color, strand}] (실시간 구독·요약용)
export function strandLanes(data, strandIds, excludePublic) {
  const lanes = new Map()
  const routes = []
  if (!strandIds.length) return { lanes, routes }
  const on = new Set(strandIds)
  const colorOf = new Map(strandIds.map((id, k) => [id, strandColor(k)]))
  const order = new Map(strandIds.map((id, k) => [id, k]))
  for (const r of data.routes) {
    if (r.strand == null || (excludePublic && r.type === PUBLIC_TYPE)) continue
    const sid = selectedAncestor(data, r.strand, on)
    if (sid == null) continue
    routes.push({ ri: r.i, key: `s${sid}`, color: colorOf.get(sid), strand: sid })
  }
  for (const { ri, key, color, strand } of routes) {
    const r = data.routes[ri]
    for (const si of new Set(r.segs)) {
      if (!lanes.has(si)) lanes.set(si, [])
      const list = lanes.get(si)
      let l = list.find((x) => x.key === key)
      if (!l) list.push((l = { key, color, trips: 0, width: 0, order: order.get(strand) }))
      l.trips += r.trips
    }
  }
  for (const list of lanes.values()) {
    for (const l of list) l.width = laneWidth(l.trips)
    list.sort((a, b) => a.order - b.order)
  }
  return { lanes, routes }
}

// 가닥(하위 포함)에 속한 노선명 (공영 제외 반영)
export function strandRouteNames(data, sid, excludePublic) {
  const on = new Set([sid])
  const out = new Set()
  for (const r of data.routes) {
    if (r.strand == null || (excludePublic && r.type === PUBLIC_TYPE)) continue
    if (selectedAncestor(data, r.strand, on) != null) out.add(r.name)
  }
  return [...out]
}
