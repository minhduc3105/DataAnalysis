import { Cover } from '../components/Cover'
import { useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api, type EntityDetail, type Neighbor } from '../api'
import { EgoGraph } from '../components/EgoGraph'
import { Card, ErrorBox, Loading, Stat, TypeBadge } from '../components/ui'
import { useAsync } from '../hooks'
import { RELATION_LABEL, fold, fmt } from '../labels'

const inverse: Record<string, string> = {
  PERFORMED: 'Trình bày',
  FEATURED_ON: 'Góp giọng',
  COMPOSED: 'Sáng tác',
  PRODUCED: 'Sản xuất',
  MEMBER_OF: 'Thành viên',
  TRACK_OF: 'Danh sách bài hát',
  RELEASED_BY: 'Tác phẩm phát hành',
  ORGANIZED_BY: 'Tổ chức',
  AMBASSADOR_OF: 'Đại diện',
  PERFORMED_AT: 'Nghệ sĩ biểu diễn',
}
const label = (n: Neighbor) => (!n.outgoing && inverse[n.relation]) || RELATION_LABEL[n.relation] || n.relation

export function EntityPage({ embedded = false }: { embedded?: boolean }) {
  const { id = '' } = useParams()
  const ent = useAsync(() => api.entity(id, 300, true), [id])
  if (ent.error) return <ErrorBox error={ent.error} />
  if (ent.loading || !ent.data) return <Loading />
  return <Details key={ent.data.id} e={ent.data} embedded={embedded} />
}

function Details({ e, embedded }: { e: EntityDetail; embedded: boolean }) {
  const [graphHidden, setGraphHidden] = useState<string[]>([])
  const [listHidden, setListHidden] = useState<string[]>([])
  const [q, search] = useState('')
  const [order, sort] = useState('Nổi bật')
  const [count, more] = useState(30)
  const [picked, setPicked] = useState<Neighbor | null>(null)
  const ev = useAsync(() => (picked ? api.evidence(picked.relation_id) : Promise.resolve([])), [picked?.relation_id])

  const p = e.props
  const latest = e.neighbors
    .filter((n) => n.last_seen)
    .sort((a, b) => b.last_seen!.localeCompare(a.last_seen!))
    .slice(0, 10)
  const matches = e.neighbors.filter((n) => !listHidden.includes(n.relation) && fold(n.name).includes(fold(q)))
  if (order === 'Năm') matches.sort((a, b) => (b.first_year ?? 0) - (a.first_year ?? 0))
  if (order === 'Số nguồn') matches.sort((a, b) => (b.n_documents ?? 0) - (a.n_documents ?? 0))
  function filters(scope: 'graph' | 'list') {
    const graph = scope === 'graph'
    const hidden = graph ? graphHidden : listHidden
    const visibleCount = graph ? e.neighbors.filter((n) => !hidden.includes(n.relation)).length : matches.length
    function apply(next: string[]) {
      if (graph) {
        setGraphHidden(next)
        if (picked && next.includes(picked.relation) && !hidden.includes(picked.relation)) setPicked(null)
      } else {
        setListHidden(next)
        more(30)
      }
    }
    return (
      <div className="radar-chips" role="group" aria-label={graph ? 'Lọc mạng quanh thực thể' : 'Lọc liên kết nổi bật'}>
        {e.relation_counts.map((r) => (
          <button
            key={r.relation}
            aria-pressed={!hidden.includes(r.relation)}
            onClick={() => {
              apply(hidden.includes(r.relation) ? hidden.filter((h) => h !== r.relation) : [...hidden, r.relation])
            }}
          >
            {RELATION_LABEL[r.relation] ?? r.relation} · {r.n}
          </button>
        ))}
        <button onClick={() => apply([])}>Hiện tất cả</button>
        <small>
          {visibleCount}/{e.neighbors.length} liên kết
        </small>
      </div>
    )
  }
  const fields: Record<string, string> = {
    season_or_year: 'Mùa / năm',
    release_year: 'Năm phát hành',
    event_date: 'Ngày diễn ra',
    location: 'Địa điểm',
    genre_group: 'Dòng nhạc',
    country: 'Quốc gia',
    founded_year: 'Năm thành lập',
  }
  const artist = ['Person', 'Group'].includes(e.type)
  return (
    <div className="space-y-6 radar-detail">
      {!embedded && (
        <>
          <Cover key={e.id} photos={e.photos} id={e.id} name={e.name} type={e.type}>
            {Array.isArray(p.aliases) &&
              Array.from(p.aliases)
                .filter((alias) => alias.toLowerCase() !== e.name.toLowerCase())
                .slice(0, 5)
                .join(' · ')}
          </Cover>
          {e.type === 'Person' && <ArtistTabs id={e.id} />}
          <div className="entity-facts">
            {Object.entries(fields).map(([k, title]) =>
              p[k] ? (
                <div key={k}>
                  <strong>{title}</strong>
                  {p[k]}
                </div>
              ) : null,
            )}
            {typeof p.official_url === 'string' && /^https?:\/\//.test(p.official_url) && (
              <div>
                <strong>Trang chính thức</strong>
                <a href={p.official_url} rel="noreferrer" target="_blank">
                  Mở trang ↗
                </a>
              </div>
            )}

            {e.relation_counts.map((r) => {
              if (e.type === 'Person' && !['MEMBER_OF', 'CONTESTANT_ON', 'COACH_ON', 'JUDGE_ON'].includes(r.relation))
                return null
              const rows = e.neighbors.filter((n) => n.relation === r.relation && n.last_seen)
              if (!rows.length) return null
              const links = rows.map((n) => (
                <Link key={n.relation_id} to={'/entity/' + n.id}>
                  {n.name}
                </Link>
              ))
              return (
                <div key={r.relation}>
                  <strong>{label(rows[0])}</strong>
                  {links.slice(0, 6)}
                  {links.length > 6 && (
                    <details>
                      <summary>Thêm {links.length - 6}</summary>
                      {links.slice(6)}
                    </details>
                  )}
                </div>
              )
            })}
          </div>
        </>
      )}
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-5">
        <Stat label="Liên kết" value={fmt(e.relation_counts.reduce((s, r) => s + r.n, 0))} />
        {artist && p.pagerank_normalized != null && (
          <>
            <Stat label="PageRank" value={fmt(p.pagerank_normalized, 6)} hint="chuẩn hóa trên mạng hợp tác" />
            <Stat label="Cộng đồng" value={fmt(p.community)} />
            <Stat label="Lõi k-core" value={fmt(p.core)} />
          </>
        )}
        <Stat label="Tài liệu nhắc đến" value={fmt(p.n_documents)} />
      </div>

      <div className="grid gap-6 xl:grid-cols-3">
        <Card
          className="xl:col-span-2"
          title="Mạng quanh thực thể"
          subtitle="Chọn một cạnh để xem nguồn. Chọn lại nút để chuyển giữa các quan hệ."
        >
          {filters('graph')}
          <EgoGraph
            center={e}
            neighbors={e.neighbors}
            hidden={graphHidden}
            selected={picked && !graphHidden.includes(picked.relation) ? picked.relation_id : undefined}
            onSelect={setPicked}
          />
        </Card>
        <Card
          title="Bằng chứng"
          subtitle={
            picked
              ? `${e.name} — ${RELATION_LABEL[picked.relation] ?? picked.relation} — ${picked.name}`
              : 'Chọn một liên kết trên đồ thị'
          }
        >
          {!picked ? (
            <div className="text-sm text-slate-400">
              Mỗi cạnh trong đồ thị đều truy được về câu gốc trong bài báo, mô tả video hoặc dữ liệu Spotify.
            </div>
          ) : ev.error ? (
            <ErrorBox error={ev.error} />
          ) : ev.loading ? (
            <Loading />
          ) : (
            <ul className="space-y-3">
              <li>
                <Link to={'/entity/' + picked.id}>Mở hồ sơ {picked.name} ↗</Link>
              </li>
              {!ev.data?.length && <li>Chưa có nguồn cho liên kết này.</li>}
              {(ev.data ?? []).map((x, i) => (
                <li key={i} className="rounded-xl bg-slate-50 p-3 text-sm">
                  <p className="text-slate-700">“{x.quote}”</p>
                  <a
                    href={x.url}
                    target="_blank"
                    rel="noreferrer"
                    className="mt-2 flex items-center gap-1 text-xs text-brand-600 hover:underline"
                  >
                    {x.source} · {x.published_at?.slice(0, 10)} ↗
                  </a>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>

      <Card title="Mới nhất" subtitle="Theo ngày đăng của bằng chứng gần nhất">
        <table className="w-full text-sm">
          <tbody>
            {latest.map((n, i) => (
              <tr
                key={i}
                tabIndex={0}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && event.target === event.currentTarget) event.currentTarget.click()
                }}
                aria-selected={picked?.relation_id === n.relation_id}
                className="cursor-pointer border-t border-slate-100 hover:bg-slate-50"
                onClick={() => {
                  setPicked(n)
                  document.querySelector('.radar-map')?.scrollIntoView({ block: 'center' })
                }}
              >
                <td className="py-2 text-xs tabular-nums text-slate-400">{n.last_seen?.slice(0, 10)}</td>
                <td className="py-2 text-slate-500">{RELATION_LABEL[n.relation] ?? n.relation}</td>
                <td className="py-2">
                  <Link
                    to={`/entity/${n.id}`}
                    onClick={(ev) => ev.stopPropagation()}
                    className="font-medium text-slate-800 hover:text-brand-600"
                  >
                    {n.name}
                  </Link>
                </td>
                <td className="py-2">
                  <TypeBadge type={n.type} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>

      <Card title="Liên kết nổi bật">
        {filters('list')}
        <div className="radar-chips">
          <input placeholder="Tìm thực thể" value={q} onChange={(ev) => search(ev.target.value)} />
          <select aria-label="Sắp xếp" value={order} onChange={(ev) => sort(ev.target.value)}>
            {['Nổi bật', 'Năm', 'Số nguồn'].map((x) => (
              <option key={x}>{x}</option>
            ))}
          </select>
        </div>
        {!matches.length && <p>Không có liên kết phù hợp.</p>}
        <table className="w-full text-sm">
          <tbody>
            {matches.slice(0, count).map((n, i) => (
              <tr
                key={i}
                tabIndex={0}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && event.target === event.currentTarget) event.currentTarget.click()
                }}
                aria-selected={picked?.relation_id === n.relation_id}
                className="cursor-pointer border-t border-slate-100 hover:bg-slate-50"
                onClick={() => {
                  setPicked(n)
                  document.querySelector('.radar-map')?.scrollIntoView({ block: 'center' })
                }}
              >
                <td className="py-2 text-slate-500">{RELATION_LABEL[n.relation] ?? n.relation}</td>
                <td className="py-2">
                  <Link
                    to={`/entity/${n.id}`}
                    onClick={(ev) => ev.stopPropagation()}
                    className="font-medium text-slate-800 hover:text-brand-600"
                  >
                    {n.name}
                  </Link>
                </td>
                <td className="py-2">
                  <TypeBadge type={n.type} />
                </td>
                <td className="py-2 text-right text-xs tabular-nums text-slate-400">
                  {n.n_documents} nguồn · {n.first_year ?? ''}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        {matches.length > count && <button onClick={() => more(count + 30)}>Xem thêm →</button>}
      </Card>
    </div>
  )
}

function ArtistTabs({ id }: { id: string }) {
  const artists = useAsync(() => api.magazineArtists(), [])
  if (!artists.data?.some((a) => a.id === id)) return null
  return (
    <nav className="mag-profile-tabs">
      <Link to={'/artists/' + id}>Hồ sơ</Link>
      <Link to={'/entity/' + id} aria-current="page">
        Mạng quan hệ
      </Link>
      <Link to={'/artists/' + id + '?section=articles'}>Bài báo</Link>
      <Link to={'/artists/' + id + '?section=videos'}>MV & video</Link>
    </nav>
  )
}
