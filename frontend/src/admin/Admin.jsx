// 관리자 페이지: 가닥(계층) 편집과 노선 지정. 백엔드 /api/admin (X-Admin-Token) 을 부른다.
// 편집은 DB에 바로 저장되고, 뷰어 반영은 "웹 데이터 다시 만들기"(⑤ export)를 눌러야 한다.
import { useCallback, useEffect, useMemo, useState } from 'react'
import { compareRouteName } from '../data.js'

const TOKEN_KEY = 'asanbis_admin_token'
const PUBLIC_TYPE = '101'

class ApiError extends Error {
  constructor(status, detail) {
    super(typeof detail === 'string' ? detail : JSON.stringify(detail))
    this.status = status
  }
}

async function api(token, method, path, body) {
  const res = await fetch(`/api/admin${path}`, {
    method,
    headers: { 'X-Admin-Token': token, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined,
  })
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new ApiError(res.status, data.detail || res.statusText)
  return data
}

// 가닥 색인: 최상위 권역, 경로 이름, 하위 목록
function indexStrands(strands) {
  const byId = new Map(strands.map((s) => [s.id, { ...s, children: [] }]))
  for (const s of byId.values()) {
    if (s.parent != null && byId.has(s.parent)) byId.get(s.parent).children.push(s)
  }
  const sortKids = (a, b) => a.order - b.order || a.id - b.id
  for (const s of byId.values()) {
    s.children.sort(sortKids)
    const path = [s.name]
    let p = s
    while (p.parent != null && byId.has(p.parent)) {
      p = byId.get(p.parent)
      path.unshift(p.name)
    }
    s.path = path.join(' › ')
    s.rootGroup = p.group
  }
  return byId
}

function descendants(s) {
  return [s.id, ...s.children.flatMap(descendants)]
}

export default function Admin() {
  const [token, setToken] = useState(() => sessionStorage.getItem(TOKEN_KEY) || '')
  const [tokenInput, setTokenInput] = useState('')
  const [snap, setSnap] = useState(null)
  const [msg, setMsg] = useState(null) // {kind: 'ok'|'err', text}
  const [busy, setBusy] = useState(false)
  const [dirty, setDirty] = useState(false)
  const [group, setGroup] = useState(() => new URLSearchParams(location.hash.slice(1)).get('g') || '1')
  const [picked, setPicked] = useState(() => new Set()) // route_id
  const [target, setTarget] = useState('') // 지정할 strand id (문자열)
  const [query, setQuery] = useState('')
  const [onlyUnassigned, setOnlyUnassigned] = useState(false)
  const [open, setOpen] = useState(() => new Set()) // 방향을 펼친 노선명

  const load = useCallback(async () => {
    if (!token) return
    try {
      setSnap(await api(token, 'GET', '/strands'))
    } catch (e) {
      if (e.status === 401 || e.status === 404) {
        sessionStorage.removeItem(TOKEN_KEY)
        setToken('')
      }
      setMsg({ kind: 'err', text: e.status === 404 ? '관리 API가 꺼져 있습니다(ASANBIS_ADMIN_TOKEN 미설정).' : e.message })
    }
  }, [token])

  useEffect(() => {
    load()
  }, [load])
  useEffect(() => {
    history.replaceState(null, '', `#g=${group}`)
    setPicked(new Set())
    setTarget('')
  }, [group])

  // 편집 한 번: API 호출 → 다시 읽기. 실패하면 메시지.
  const act = async (fn, okText) => {
    setBusy(true)
    try {
      await fn()
      await load()
      setDirty(true)
      if (okText) setMsg({ kind: 'ok', text: okText })
    } catch (e) {
      setMsg({ kind: 'err', text: e.message })
    } finally {
      setBusy(false)
    }
  }
  const call = (method, path, body) => api(token, method, path, body)

  const strands = useMemo(() => (snap ? indexStrands(snap.strands) : new Map()), [snap])
  const roots = useMemo(
    () => [...strands.values()].filter((s) => s.rootGroup === group && (s.parent == null || !strands.has(s.parent)))
      .sort((a, b) => a.order - b.order || a.id - b.id),
    [strands, group],
  )
  const groupStrands = useMemo(() => roots.flatMap((r) => descendants(r).map((id) => strands.get(id))), [roots, strands])

  // 노선 목록: 이 권역 번호의 노선 + 이 권역 가닥에 지정된 노선 (+ 검색하면 다른 권역 노선도)
  const rows = useMemo(() => {
    if (!snap) return []
    const q = query.trim()
    const inGroup = (r) => r.group === group || (r.strand != null && strands.get(r.strand)?.rootGroup === group)
    const list = snap.routes.filter((r) => (q ? r.name.includes(q) : inGroup(r)))
      .filter((r) => !onlyUnassigned || r.strand == null)
    const byName = new Map()
    for (const r of list) {
      if (!byName.has(r.name)) byName.set(r.name, [])
      byName.get(r.name).push(r)
    }
    return [...byName.entries()].sort((a, b) => compareRouteName(a[0], b[0]))
      .sort((a, b) => a[1].every((r) => r.type === PUBLIC_TYPE) - b[1].every((r) => r.type === PUBLIC_TYPE))
      .map(([name, routes]) => ({ name, routes }))
  }, [snap, group, query, onlyUnassigned, strands])

  const countOf = useMemo(() => {
    const m = new Map()
    for (const r of snap?.routes || []) if (r.strand != null) m.set(r.strand, (m.get(r.strand) || 0) + 1)
    return m
  }, [snap])

  if (!token) {
    return (
      <div className="admin login">
        <h1>가닥 관리</h1>
        <p className="muted">관리 토큰(ASANBIS_ADMIN_TOKEN)을 입력하세요. 이 탭을 닫으면 지워집니다.</p>
        {msg && <p className={msg.kind === 'err' ? 'warn' : ''}>{msg.text}</p>}
        <form onSubmit={(e) => {
          e.preventDefault()
          sessionStorage.setItem(TOKEN_KEY, tokenInput)
          setToken(tokenInput)
          setMsg(null)
        }}>
          <input className="search" type="password" value={tokenInput} onChange={(e) => setTokenInput(e.target.value)}
            placeholder="관리 토큰" autoFocus />
          <button className="btn primary" type="submit">들어가기</button>
        </form>
      </div>
    )
  }
  if (!snap) return <div className="admin"><p>불러오는 중… {msg && <span className="warn">{msg.text}</span>}</p></div>

  const g = snap.groups.find((x) => x.code === group)
  const togglePick = (ids, on) => setPicked((p) => {
    const n = new Set(p)
    ids.forEach((id) => (on ? n.add(id) : n.delete(id)))
    return n
  })

  // ---------- 가닥 편집 ----------
  const addStrand = (parent) => {
    const name = prompt(parent ? `"${strands.get(parent).name}" 아래에 만들 갈래 이름` : `${g.label}에 만들 가닥 이름`)
    if (!name?.trim()) return
    act(() => call('POST', '/strands', parent ? { parent, name } : { group, name }), `가닥 "${name}"을 만들었습니다.`)
  }
  const rename = (s) => {
    const name = prompt('새 이름', s.name)
    if (!name?.trim() || name === s.name) return
    act(() => call('PATCH', `/strands/${s.id}`, { name }))
  }
  const editNote = (s) => {
    const note = prompt('메모(근거 등, 200자)', s.note || '')
    if (note === null) return
    act(() => call('PATCH', `/strands/${s.id}`, { note }))
  }
  const move = (s, dir) => {
    const sibs = s.parent != null && strands.has(s.parent) ? strands.get(s.parent).children : roots
    const k = sibs.findIndex((x) => x.id === s.id)
    const j = k + dir
    if (j < 0 || j >= sibs.length) return
    const order = sibs.map((x) => x.id)
    ;[order[k], order[j]] = [order[j], order[k]]
    // 형제 순서를 1, 2, 3 … 으로 다시 매긴다(바뀐 것만 저장)
    act(async () => {
      for (let i = 0; i < order.length; i++) {
        const x = strands.get(order[i])
        if (x.order !== i + 1) await call('PATCH', `/strands/${x.id}`, { order: i + 1 })
      }
    })
  }
  const reparent = (s, value) => {
    const parent = value === '' ? null : Number(value)
    act(() => call('PATCH', `/strands/${s.id}`, { parent }), `"${s.name}"을 옮겼습니다.`)
  }
  const changeGroup = (s, code) => {
    if (!confirm(`"${s.name}"(하위 포함)을 ${snap.groups.find((x) => x.code === code)?.label}로 옮길까요?`)) return
    act(() => call('PATCH', `/strands/${s.id}`, { group: code }), `"${s.name}"을 다른 권역으로 옮겼습니다.`)
  }
  const remove = (s) => {
    const n = countOf.get(s.id) || 0
    if (!confirm(`"${s.name}"을 지울까요?${n ? ` 지정된 노선 ${n}개(방향)는 미지정이 됩니다.` : ''}`)) return
    act(() => call('DELETE', `/strands/${s.id}`), `"${s.name}"을 지웠습니다.`)
  }

  // ---------- 노선 지정 ----------
  const assign = (ids, strand) =>
    act(() => call('PUT', '/route-strands', { route_ids: ids, strand }),
      strand == null ? `노선 ${ids.length}개(방향) 지정을 풀었습니다.` : `노선 ${ids.length}개(방향)를 "${strands.get(strand).path}"에 지정했습니다.`)

  const runExport = async () => {
    setBusy(true)
    setMsg({ kind: 'ok', text: '웹 데이터를 만드는 중…' })
    try {
      const r = await call('POST', '/export')
      setMsg({ kind: r.ok ? 'ok' : 'err', text: r.ok ? '웹 데이터를 다시 만들었습니다. 뷰어를 새로고침하면 반영됩니다.' : `실패(코드 ${r.code}): ${r.log.slice(-300)}` })
      if (r.ok) setDirty(false)
    } catch (e) {
      setMsg({ kind: 'err', text: e.message })
    } finally {
      setBusy(false)
    }
  }

  const strandOptions = (exclude = new Set()) =>
    groupStrands.filter((s) => !exclude.has(s.id)).map((s) => (
      <option key={s.id} value={s.id}>{'　'.repeat(s.path.split(' › ').length - 1)}{s.name}</option>
    ))

  const node = (s, depth) => {
    const kids = new Set(descendants(s))
    const total = [...kids].reduce((a, id) => a + (countOf.get(id) || 0), 0)
    return (
      <li key={s.id}>
        <div className={`snode ${String(s.id) === target ? 'target' : ''}`}>
          <button className="sname" onClick={() => setTarget(String(s.id))} title="노선 지정 대상으로 고르기">
            {s.name}
            <span className="muted small"> {countOf.get(s.id) || 0}{s.children.length ? ` / 하위 포함 ${total}` : ''}</span>
          </button>
          {s.note && <span className="snote muted small" title={s.note}>메모</span>}
          <span className="sact">
            <button className="ib" onClick={() => move(s, -1)} disabled={busy} title="위로">↑</button>
            <button className="ib" onClick={() => move(s, 1)} disabled={busy} title="아래로">↓</button>
            <button className="ib" onClick={() => addStrand(s.id)} disabled={busy} title="하위 갈래 추가">＋</button>
            <button className="ib" onClick={() => rename(s)} disabled={busy} title="이름 바꾸기">✎</button>
            <button className="ib" onClick={() => editNote(s)} disabled={busy} title="메모">✉</button>
            <select className="ib" value={s.parent ?? ''} disabled={busy} title="상위 가닥"
              onChange={(e) => reparent(s, e.target.value)}>
              <option value="">(최상위)</option>
              {strandOptions(kids)}
            </select>
            {depth === 0 && (
              <select className="ib" value={s.group} disabled={busy} title="보여 줄 권역"
                onChange={(e) => changeGroup(s, e.target.value)}>
                {snap.groups.map((x) => <option key={x.code} value={x.code}>{x.code === 'X' ? '기타' : `${x.code}00`}</option>)}
              </select>
            )}
            <button className="ib danger" onClick={() => remove(s)} disabled={busy || s.children.length > 0}
              title={s.children.length ? '하위 가닥이 있어 지울 수 없습니다' : '지우기'}>×</button>
          </span>
        </div>
        {s.children.length > 0 && <ul>{s.children.map((c) => node(c, depth + 1))}</ul>}
      </li>
    )
  }

  const pickedIds = [...picked]
  const allIds = rows.flatMap((r) => r.routes.map((x) => x.route_id))

  return (
    <div className="admin">
      <header className="ahead">
        <h1>가닥 관리</h1>
        <span className="muted small">
          활성 버전 {snap.version?.version_id} · 수집 {String(snap.version?.source_crawled_at || '').slice(0, 10)}
        </span>
        <span className="grow" />
        <a className="link" href="./">뷰어</a>
        <button className={`btn ${dirty ? 'primary' : ''}`} onClick={runExport} disabled={busy}>
          웹 데이터 다시 만들기{dirty ? ' (변경 있음)' : ''}
        </button>
        <button className="link" onClick={() => { sessionStorage.removeItem(TOKEN_KEY); setToken('') }}>나가기</button>
      </header>
      {msg && <div className={`amsg ${msg.kind}`}>{msg.text}</div>}
      {snap.orphans.length > 0 && (
        <div className="amsg err">
          활성 버전에 없는 노선 {snap.orphans.length}개에 가닥 지정이 남아 있습니다(개편으로 route_id가 바뀜):{' '}
          {snap.orphans.slice(0, 8).map((o) => o.route_id).join(', ')}
        </div>
      )}

      <div className="chips agroups">
        {snap.groups.map((x) => (
          <button key={x.code} className={`chip ${x.code === group ? 'on' : ''}`}
            style={x.code === group ? { background: x.color, borderColor: x.color } : { borderColor: x.color }}
            onClick={() => setGroup(x.code)} title={x.label}>
            {x.code === 'X' ? '기타' : `${x.code}00`}
          </button>
        ))}
      </div>

      <div className="acols">
        <section className="apanel">
          <div className="list-head">
            <h2>{g?.label} 가닥</h2>
            <button className="btn" onClick={() => addStrand(null)} disabled={busy}>＋ 가닥 추가</button>
          </div>
          {roots.length === 0 && <p className="muted small">아직 가닥이 없습니다.</p>}
          <ul className="stree">{roots.map((s) => node(s, 0))}</ul>
          <p className="muted small">
            이름을 누르면 오른쪽 노선 지정 대상이 됩니다. 숫자는 지정된 방향 수입니다. 하위 가닥이 있으면 지울 수 없고,
            가닥을 지우면 그 노선은 미지정이 됩니다.
          </p>
        </section>

        <section className="apanel">
          <div className="list-head">
            <h2>노선 {rows.length}개</h2>
            <label className="check small">
              <input type="checkbox" checked={onlyUnassigned} onChange={(e) => setOnlyUnassigned(e.target.checked)} />
              미지정만
            </label>
          </div>
          <input className="search" type="search" value={query} onChange={(e) => setQuery(e.target.value)}
            placeholder="노선번호 검색 (다른 권역 노선도 찾음, 예: 510)" />

          <div className="abulk">
            <label className="check small">
              <input type="checkbox" checked={allIds.length > 0 && allIds.every((id) => picked.has(id))}
                onChange={(e) => togglePick(allIds, e.target.checked)} />
              전체
            </label>
            <span className="small">선택 {pickedIds.length}개(방향) →</span>
            <select value={target} onChange={(e) => setTarget(e.target.value)}>
              <option value="">가닥 고르기</option>
              {strandOptions()}
            </select>
            <button className="btn primary" disabled={busy || !pickedIds.length || !target}
              onClick={() => assign(pickedIds, Number(target)).then(() => setPicked(new Set()))}>지정</button>
            <button className="btn" disabled={busy || !pickedIds.length}
              onClick={() => assign(pickedIds, null).then(() => setPicked(new Set()))}>지정 해제</button>
          </div>

          <div className="aroutes">
            {rows.map(({ name, routes }) => {
              const ids = routes.map((r) => r.route_id)
              const sids = [...new Set(routes.map((r) => r.strand))]
              const mixed = sids.length > 1
              const on = ids.every((id) => picked.has(id))
              const some = !on && ids.some((id) => picked.has(id))
              const isOpen = open.has(name) || mixed
              const pub = routes.every((r) => r.type === PUBLIC_TYPE)
              const other = routes[0].group !== group
              return (
                <div key={name} className={`arow ${on ? 'on' : ''}`}>
                  <div className="arow-main">
                    <input type="checkbox" checked={on} ref={(el) => el && (el.indeterminate = some)}
                      onChange={(e) => togglePick(ids, e.target.checked)} aria-label={`${name} 선택`} />
                    <button className="ib" onClick={() => setOpen((o) => {
                      const n = new Set(o)
                      n.has(name) ? n.delete(name) : n.add(name)
                      return n
                    })} title="방향별로 보기">{isOpen ? '▾' : '▸'}</button>
                    <b className="gname">{name}</b>
                    <span className="gstops">{routes[0].st} ↔ {routes[0].ed}</span>
                    <span className="gmeta">
                      {pub && <span className="tag">공영</span>}
                      {other && <span className="tag" title="번호 계열이 다른 권역">{routes[0].group}00</span>}
                      {routes.reduce((a, r) => a + r.trips, 0)}회
                    </span>
                    <span className={`astrand ${sids[0] == null && !mixed ? 'none' : ''}`}>
                      {mixed ? '방향별 다름' : sids[0] == null ? '미지정' : strands.get(sids[0])?.path}
                    </span>
                  </div>
                  {isOpen && routes.map((r) => (
                    <div key={r.route_id} className="arow-dir small">
                      <input type="checkbox" checked={picked.has(r.route_id)}
                        onChange={(e) => togglePick([r.route_id], e.target.checked)} aria-label={`${r.route_id} 선택`} />
                      <span>{r.st} → {r.ed}</span>
                      <span className="muted">{r.route_id} · {r.trips}회</span>
                      <span className={`astrand ${r.strand == null ? 'none' : ''}`}>
                        {r.strand == null ? '미지정' : strands.get(r.strand)?.path}
                      </span>
                    </div>
                  ))}
                </div>
              )
            })}
            {rows.length === 0 && <p className="muted small">노선이 없습니다.</p>}
          </div>
        </section>
      </div>
    </div>
  )
}
