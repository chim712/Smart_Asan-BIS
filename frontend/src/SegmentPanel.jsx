// 도로 클릭(탭) 패널: 클릭한 지점의 구간마다 지나는 노선과 평일 운행횟수 목록.
// 상·하행 구간은 몇 m 떨어져 겹치므로 한 번 클릭에 두 구간이 잡히는 일이 흔하다 → 방향별로 나눠 보여 준다.

const COMPASS = ['북', '북동', '동', '남동', '남', '남서', '서', '북서']

// 구간 진행 방위 (SVG 좌표는 y가 아래로 커지므로 북쪽 = -y)
function bearing(pts) {
  const [x0, y0] = pts[0]
  const [x1, y1] = pts[pts.length - 1]
  const deg = (Math.atan2(x1 - x0, -(y1 - y0)) * 180) / Math.PI
  return COMPASS[((Math.round(deg / 45) % 8) + 8) % 8]
}

function lenLabel(m) {
  return m >= 1000 ? `${(m / 1000).toFixed(2)}km` : `${m}m`
}

export default function SegmentPanel({ data, segs, names, onToggleName, onAddNames, onClose }) {
  const allNames = [...new Set(segs.flatMap((si) => data.segments[si].routes.map((ri) => data.routes[ri].name)))]
  const missing = allNames.filter((n) => !names.includes(n))
  return (
    <div className="seg-panel" role="dialog" aria-label="도로 구간 노선 목록">
      <div className="seg-head">
        <b>이 도로를 지나는 노선</b>
        {missing.length > 0 && (
          <button className="link" onClick={() => onAddNames(missing)}>모두 선택</button>
        )}
        <button className="x" onClick={onClose} aria-label="닫기">×</button>
      </div>
      <div className="seg-body">
        {segs.map((si) => {
          const s = data.segments[si]
          const rows = s.routes.map((ri) => data.routes[ri]).sort((a, b) => b.trips - a.trips || a.name.localeCompare(b.name, 'ko'))
          return (
            <div key={si} className="seg-block">
              <div className="seg-sub">
                {bearing(s.pts)}쪽 방향 · 평일 <b>{s.trips}</b>회 · {lenLabel(s.len)} · 노선 {rows.length}개
              </div>
              {rows.map((r) => {
                const on = names.includes(r.name)
                return (
                  <button key={r.i} className={`seg-row ${on ? 'on' : ''}`} onClick={() => onToggleName(r.name)}
                    aria-pressed={on} title={on ? '선택 해제' : '노선 선택'}>
                    <span className="dot" style={{ background: data.groupByCode[r.group]?.color }} />
                    <b className="gname">{r.name}</b>
                    <span className="gstops">{r.st} → {r.ed}</span>
                    <span className="gmeta">{r.trips}회</span>
                  </button>
                )
              })}
            </div>
          )
        })}
      </div>
    </div>
  )
}
