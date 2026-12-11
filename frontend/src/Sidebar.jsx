import { useMemo, useState } from 'react'
import { NO_STRAND, ROUTE_COLORS, groupRouteNames, routeColor, strandColor, strandTree } from './selection.js'

const MAX_RESULTS = 40

function km(m) {
  return `${(m / 1000).toFixed(1)}km`
}

// 목록용 짧은 정류소명: 괄호 설명 제거 (시외버스터미널(환승정류장) → 시외버스터미널)
function shortStop(name) {
  return (name || '').replace(/\s*\(.*?\)\s*/g, '') || name
}

function hhmm(t) {
  return t && t.length === 4 ? `${t.slice(0, 2)}:${t.slice(2)}` : '—'
}

const LIVE_STATUS = { off: '', connecting: '연결 중…', open: '연결됨', error: '연결 끊김, 다시 연결 중…' }

function LiveStatus({ data, live }) {
  const { rt, targets, over, vehicles } = live
  if (!targets.length) return <p className="live muted small">권역이나 노선을 고르면 그 노선의 차량을 보여 줍니다.</p>
  if (over) {
    return <p className="live warn small">노선이 너무 많습니다(방향 {targets.length}개). 권역을 줄이거나 노선을 골라 주세요.</p>
  }
  const resps = targets.map((t) => rt.routes.get(data.routes[t.ri].route_id)).filter(Boolean)
  const off = resps.filter((r) => r.service === 'offhours')
  const pending = targets.length - resps.length
  const failed = resps.filter((r) => r.stale).length
  const nextAt = off.map((r) => r.next_service_at).filter(Boolean).sort()[0]
  return (
    <div className="live small">
      <div>
        <span className={`live-dot ${rt.status}`} /> {LIVE_STATUS[rt.status]}
        {' '}· 차량 <b>{vehicles.length}</b>대 · 노선 {resps.length}/{targets.length}
      </div>
      {pending > 0 && <div className="muted">받는 중 {pending}개 노선</div>}
      {off.length > 0 && (
        <div className="muted">
          운행 시간 밖 {off.length}개 노선{nextAt && ` (다음 운행 ${nextAt.slice(11, 16)})`}
        </div>
      )}
      {failed > 0 && <div className="warn">갱신 실패 {failed}개 노선(이전 정보 표시)</div>}
    </div>
  )
}

export default function Sidebar({
  data, sel, setSel, names, hidden, setHidden, graph, groupRouteIdx, routeSel, strandIds, strandSel, setPreview, live,
}) {
  const [query, setQuery] = useState('')

  const groupList = useMemo(
    () => groupRouteNames(data, sel.groups, sel.excludePublic),
    [data, sel.groups, sel.excludePublic],
  )
  const toggleName = (n) => {
    setSel((s) => ({ ...s, names: s.names.includes(n) ? s.names.filter((x) => x !== n) : [...s.names, n] }))
  }
  const clearGroupNames = () => {
    const inGroups = new Set(groupList.flatMap((g) => g.names.map((x) => x.name)))
    setSel((s) => ({ ...s, names: s.names.filter((n) => !inGroups.has(n)) }))
  }

  const results = useMemo(() => {
    const q = query.trim()
    if (!q) return []
    return data.names.filter((n) => n.includes(q) && !names.includes(n)).slice(0, MAX_RESULTS)
  }, [data, query, names])

  // 권역을 끄면 그 권역의 선택 가닥도 함께 푼다
  const toggleGroup = (code) =>
    setSel((s) => {
      const off = s.groups.includes(code)
      return {
        ...s,
        groups: off ? s.groups.filter((g) => g !== code) : [...s.groups, code],
        strands: off ? s.strands.filter((id) => data.strandById.get(id)?.rootGroup !== code) : s.strands,
      }
    })
  const addName = (n) => {
    setSel((s) => ({ ...s, names: [...s.names, n] }))
    setQuery('')
  }
  const removeName = (n) => setSel((s) => ({ ...s, names: s.names.filter((x) => x !== n) }))
  const toggleDir = (ri) =>
    setHidden((h) => {
      const next = new Set(h)
      next.has(ri) ? next.delete(ri) : next.add(ri)
      return next
    })

  const groupNameCount = new Set(groupRouteIdx.map((ri) => data.routes[ri].name)).size
  const m = data.manifest

  const setTab = (tab) => setSel((s) => ({ ...s, tab }))
  const noStrandData = groupList.every((g) => g.names.every((r) => !r.strands.length))

  // 권역 노선 카드 한 줄
  const card = (group, row) => {
    const k = names.indexOf(row.name)
    const on = k >= 0
    return (
      <button
        key={row.name}
        className={`gcard ${on ? 'on' : ''}`}
        style={on ? { borderColor: routeColor(k), boxShadow: `inset 4px 0 0 ${routeColor(k)}` } : undefined}
        onClick={() => toggleName(row.name)}
        onMouseEnter={() => setPreview(row.name)}
        onFocus={() => setPreview(row.name)}
        onBlur={() => setPreview(null)}
        aria-pressed={on}
      >
        <span className="dot" style={{ background: group.color }} />
        <b className="gname">{row.name}</b>
        <span className="gstops" title={`${row.st} ↔ ${row.ed}`}>
          {shortStop(row.st)} ↔ {shortStop(row.ed)}
        </span>
        <span className="gmeta">
          {row.isPublic && <span className="tag">공영</span>}
          {row.trips}회
        </span>
      </button>
    )
  }

  // 가닥 선택: 가닥 제목을 누르면 가닥(하위 포함) 전체를 한 묶음으로 고른다
  const toggleStrand = (id) =>
    setSel((s) => ({ ...s, strands: s.strands.includes(id) ? s.strands.filter((x) => x !== id) : [...s.strands, id] }))
  // 위쪽 가닥이 선택돼 있으면 하위는 '포함됨'으로 표시
  const includedBy = (id) => {
    let p = data.strandById.get(id)?.parent
    while (p != null) {
      if (strandIds.includes(p)) return p
      p = data.strandById.get(p)?.parent
    }
    return null
  }

  // 가닥 트리 한 마디(하위 가닥은 들여 쓴다). 노선 카드는 가닥 안에서 개별로도 고를 수 있다.
  const strandNode = (group, n, depth) => {
    const k = strandIds.indexOf(n.strand.id)
    const on = k >= 0
    const inc = !on && includedBy(n.strand.id) != null
    const color = on ? strandColor(k) : inc ? strandColor(strandIds.indexOf(includedBy(n.strand.id))) : null
    return (
      <div key={n.strand.id} className={`strand ${depth ? 'sub' : ''}`}>
        <button
          className={`strand-head ${on ? 'on' : ''} ${inc ? 'inc' : ''}`}
          style={color ? { borderColor: color, ...(on ? { background: color } : {}) } : undefined}
          onClick={() => toggleStrand(n.strand.id)}
          aria-pressed={on}
          title={on ? '가닥 선택 해제' : inc ? '상위 가닥에 포함되어 선택됨 (누르면 따로 색 지정)' : '가닥 전체 선택'}
        >
          <span className="strand-box" style={color && !on ? { background: color } : undefined}>{on ? '✓' : ''}</span>
          <span className="strand-name">{depth > 0 && '└ '}{n.strand.name}</span>
          <span className="strand-meta">{n.count}개 · {n.trips}회</span>
        </button>
        {n.rows.map((row) => card(group, row))}
        {n.children.map((c) => strandNode(group, c, depth + 1))}
      </div>
    )
  }

  return (
    <aside className="sidebar">
      <header>
        <h1>아산 버스 노선망</h1>
        <p className="muted">
          버전 {m.version_id} · 수집 {m.source_crawled_at?.slice(0, 10)} · 구간 {data.segments.length} · 노선 {data.routes.length}
        </p>
      </header>

      <div className="tabs" role="tablist">
        <button role="tab" aria-selected={sel.tab === 'group'} className={sel.tab === 'group' ? 'on' : ''}
          onClick={() => setTab('group')}>
          권역·가닥{sel.groups.length > 0 && <span className="badge">{sel.groups.length}</span>}
        </button>
        <button role="tab" aria-selected={sel.tab === 'route'} className={sel.tab === 'route' ? 'on' : ''}
          onClick={() => setTab('route')}>
          노선 조회{names.length > 0 && <span className="badge">{names.length}</span>}
        </button>
      </div>

      {sel.tab === 'group' && (
        <>
          <section>
            <h2>권역</h2>
            <div className="chips">
              {data.groups.map((g) => {
                const on = sel.groups.includes(g.code)
                return (
                  <button
                    key={g.code}
                    className={`chip ${on ? 'on' : ''}`}
                    style={on ? { background: g.color, borderColor: g.color } : { borderColor: g.color }}
                    onClick={() => toggleGroup(g.code)}
                    title={g.label}
                  >
                    {g.code === 'X' ? '기타' : `${g.code}00`}
                  </button>
                )
              })}
            </div>
            <label className="check">
              <input type="checkbox" checked={sel.excludePublic}
                onChange={(e) => setSel((s) => ({ ...s, excludePublic: e.target.checked }))} />
              공영버스 제외
            </label>
            <div className="seg-toggle" role="radiogroup" aria-label="노선 목록 묶기">
              <button role="radio" aria-checked={!sel.byStrand} className={!sel.byStrand ? 'on' : ''}
                onClick={() => setSel((s) => ({ ...s, byStrand: false }))}>번호순</button>
              <button role="radio" aria-checked={sel.byStrand} className={sel.byStrand ? 'on' : ''}
                onClick={() => setSel((s) => ({ ...s, byStrand: true }))}>가닥별</button>
            </div>
          </section>

          {groupList.length === 0 && (
            <p className="muted small hint">권역 버튼을 누르면 그 권역의 노선 목록이 나옵니다.</p>
          )}
          {groupList.length > 0 && (
            <section>
              <div className="list-head">
                <h2>권역 노선 {groupNameCount}개 <span className="muted small">(방향 {groupRouteIdx.length})</span></h2>
                <span>
                  {strandIds.length > 0 && (
                    <button className="link" onClick={() => setSel((s) => ({ ...s, strands: [] }))}>
                      가닥 해제({strandIds.length})
                    </button>
                  )}
                  {groupList.some((g) => g.names.some((x) => names.includes(x.name))) && (
                    <button className="link" style={{ marginLeft: 10 }} onClick={clearGroupNames}>노선 해제</button>
                  )}
                </span>
              </div>
              {sel.byStrand && noStrandData && (
                <p className="notice-box small">
                  고른 권역에 가닥 지정이 없습니다. 가닥은 관리자 페이지에서 노선마다 지정합니다.
                </p>
              )}
              <div className="group-list" onMouseLeave={() => setPreview(null)}>
                {groupList.map(({ group, names: rows }) => (
                  <div key={group.code}>
                    {groupList.length > 1 && (
                      <h3 className="group-title" style={{ color: group.color }}>
                        {group.label} <span className="muted small">{rows.length}개</span>
                      </h3>
                    )}
                    {sel.byStrand && !noStrandData && rows.every((r) => !r.strands.length) && (
                      <p className="muted small strand-none">이 권역은 아직 가닥을 지정하지 않았습니다.</p>
                    )}
                    {sel.byStrand && rows.some((r) => r.strands.length)
                      ? (() => {
                        const { roots, unassigned } = strandTree(data, group.code, rows)
                        return (
                          <>
                            {roots.map((n) => strandNode(group, n, 0))}
                            {unassigned.length > 0 && (
                              <div className="strand">
                                <h4 className="strand-title muted">
                                  {NO_STRAND} <span className="small">{unassigned.length}개</span>
                                </h4>
                                {unassigned.map((row) => card(group, row))}
                              </div>
                            )}
                          </>
                        )
                      })()
                      : rows.map((row) => card(group, row))}
                  </div>
                ))}
              </div>
            </section>
          )}
        </>
      )}

      {sel.tab === 'route' && (
        <section>
          <h2>노선 검색</h2>
          <input
            className="search"
            type="search"
            placeholder="노선번호 (예: 45, 900)"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && results[0] && addName(results[0])}
          />
          {results.length > 0 && (
            <div className="results">
              {results.map((n) => {
                const r = data.routes[data.byName.get(n)[0]]
                return (
                  <button key={n} className="result" onClick={() => addName(n)}>
                    <span className="dot" style={{ background: data.groupByCode[r.group]?.color }} />
                    <b>{n}</b> <span className="muted">{r.st} ↔ {r.ed}</span>
                  </button>
                )
              })}
            </div>
          )}
          {names.length === 0 && !query && (
            <p className="muted small hint">노선번호를 입력하거나, 지도에서 도로를 눌러 노선을 고르세요.</p>
          )}
          {names.length > 1 && (
            <div className="list-head" style={{ marginTop: 10 }}>
              <span className="muted small">선택 노선 {names.length}개</span>
              <button className="link" onClick={() => setSel((s) => ({ ...s, names: [] }))}>모두 해제</button>
            </div>
          )}

          {names.map((n, k) => (
            <div key={n} className="route-card" style={{ borderLeftColor: ROUTE_COLORS[k % ROUTE_COLORS.length] }}>
              <div className="route-head">
                <b>{n}</b>
                <button className="x" onClick={() => removeName(n)} aria-label={`${n} 선택 해제`}>×</button>
              </div>
              {data.byName.get(n).map((ri) => {
                const r = data.routes[ri]
                return (
                  <label key={ri} className="dir">
                    <input type="checkbox" checked={!hidden.has(ri)} onChange={() => toggleDir(ri)} />
                    <span>
                      {r.st} → {r.ed}
                      <span className="muted small">
                        {' '}· 평일 {r.trips}회 · {hhmm(r.first)}~{hhmm(r.last)} · 정류소 {r.stops.length} · {km(r.length)}
                      </span>
                    </span>
                  </label>
                )
              })}
            </div>
          ))}
        </section>
      )}

      <section>
        <h2>표시</h2>
        <label className="check">
          <input type="checkbox" checked={sel.showNodes}
            onChange={(e) => setSel((s) => ({ ...s, showNodes: e.target.checked }))} />
          분기·합류 점 표시
        </label>
        <label className="check">
          <input type="checkbox" checked={sel.live}
            onChange={(e) => setSel((s) => ({ ...s, live: e.target.checked }))} />
          실시간 차량 위치
        </label>
        {sel.live && <LiveStatus data={data} live={live} />}
      </section>

      {graph && graph.segments > 0 && (
        <section className="summary">
          <h2>{routeSel.lanes.size ? '선택 노선' : strandSel.routes.length ? '선택 가닥' : '선택 권역'} 그래프</h2>
          <dl>
            <dt>구간</dt><dd>{graph.segments}</dd>
            <dt>총연장(방향별)</dt><dd>{km(graph.length)}</dd>
            <dt><span className="mark branch" />분기</dt><dd>{graph.branch.length}</dd>
            <dt><span className="mark merge" />합류</dt><dd>{graph.merge.length}</dd>
          </dl>
        </section>
      )}

      <footer className="muted small">
        가닥별 보기에서 가닥 제목을 누르면 가닥 전체(하위 포함)가 한 색으로 선택된다. 도로를 클릭(탭)하면 지나는
        노선과 운행횟수 목록이 나온다. 7단계부터 모든 정류소, 9단계부터 이름이 보인다. 휠·두 손가락·슬라이더로 확대, 끌어서 이동,
        더블클릭으로 전체 보기. 상·하행은 몇 m 떨어진 별도 구간이라 겹쳐 보인다.
      </footer>
    </aside>
  )
}
