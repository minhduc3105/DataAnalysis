import { ArrowRight, ArrowUpRight, ChevronLeft, ChevronRight, ExternalLink, FileText, Newspaper, RotateCcw } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api, ApiError, type MagazineArchive, type MagazineProfile, type MagazineArticle, type MagazineBundle, type MagazineShow } from '../api'
import { EChart } from '../components/EChart'
import { ErrorBox, Loading } from '../components/ui'
import { useAsync, useDebounced } from '../hooks'
import { RELATION_LABEL } from '../labels'

const number = (value: number) => new Intl.NumberFormat('vi-VN').format(value)
const date = (value: string | null) => value && /^\d{4}-\d{2}-\d{2}/.test(value) ? value.slice(0, 10).split('-').reverse().join('/') : 'Chưa rõ ngày xuất bản'
const title = (item: MagazineArticle) => item.title || `Tài liệu ${item.document_id}`
const showQuery = (showId: string, days = 30) => showId ? `?show_id=${encodeURIComponent(showId)}&days=${days}` : `?days=${days}`

function ScopeNote({ bundle }: { bundle: MagazineBundle }) {
  return <p className="mag-scope-note">{bundle.roster_status === 'needs_review' ? 'Danh sách tham gia show trong đồ thị còn liên kết chờ kiểm tra; tin và số liệu dưới đây chỉ là kết quả quan sát từ các liên kết đó.' : 'Danh sách nghệ sĩ dựa trên liên kết tham gia show đã xác nhận.'} Lượt nhắc là số tài liệu trong nguồn thu thập, không đo mức độ nổi tiếng.</p>
}

function ShowFilter({ shows, value, onChange }: { shows: MagazineShow[]; value: string; onChange: (value: string) => void }) {
  return <div className="mag-show-filter" role="group" aria-label="Lọc theo chương trình">
    <button aria-pressed={!value} onClick={() => onChange('')}>Tất cả show</button>
    {shows.map((show) => <button key={show.id} aria-pressed={value === show.id} onClick={() => onChange(show.id)}>{show.name}</button>)}
  </div>
}

function YouTubeIcon({ size = 24 }: { size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
    <rect x="1" y="4" width="22" height="16" rx="4" fill="currentColor" />
    <path d="m10 8 6 4-6 4z" fill="#762b32" />
  </svg>
}

function SpotifyIcon({ size = 24 }: { size?: number }) {
  return <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
    <circle cx="12" cy="12" r="12" fill="currentColor" />
    <path d="M5.5 9c4.5-1.3 9.2-.7 13 1.5M6.5 12.4c3.8-1 7.6-.5 10.8 1.3M7.5 15.6c3-.7 6-.3 8.6 1.1" fill="none" stroke="#093322" strokeWidth="1.65" strokeLinecap="round" />
  </svg>
}

function articleKind(item: MagazineArticle) {
  const platform = item.platform?.toLowerCase()
  if (platform === 'web' || item.content_tag === 'press') return { kind: 'press', label: 'Tin tức', Icon: Newspaper }
  if (platform === 'spotify') return { kind: 'spotify', label: 'Tác phẩm · Spotify', Icon: SpotifyIcon }
  if (platform === 'youtube') {
    const music = item.content_tag === 'mv_audio' || item.content_tag === 'release'
    return { kind: 'youtube', label: music ? 'Tác phẩm · YouTube' : 'Video · YouTube', Icon: YouTubeIcon }
  }
  return { kind: 'document', label: 'Tài liệu', Icon: FileText }
}

function ArticleMeta({ item }: { item: MagazineArticle }) {
  const { kind, label, Icon } = articleKind(item)
  return <p className="mag-story-meta">
    <span className={`mag-kind mag-kind--${kind}`}><Icon size={14} />{label}</span>
    {item.platform === 'spotify' && item.url
      ? <a href={item.url} target="_blank" rel="noreferrer">{item.source || 'Spotify'}</a>
      : item.source && <span>{item.source}</span>}
    <time>{date(item.published_at)}</time>
  </p>
}

const articleImage = (item: MagazineArticle) => item.thumbnail_url || item.image_url

function ArticleMedia({ item, to, external = false }: { item: MagazineArticle; to?: string; external?: boolean }) {
  const { kind, Icon } = articleKind(item)
  const [loaded, setLoaded] = useState<{ id: string; url: string } | null>(null)
  const mediaRef = useRef<HTMLAnchorElement>(null)
  const image = articleImage(item) || (loaded?.id === item.document_id ? loaded.url : null)
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  const documentId = item.document_id
  const platform = item.platform
  const existingImage = articleImage(item)
  useEffect(() => {
    const node = mediaRef.current
    if (!node || platform !== 'web' || existingImage) return
    let active = true
    const observer = new IntersectionObserver(([entry]) => {
      if (!entry.isIntersecting) return
      observer.disconnect()
      api.magazineThumbnail(documentId).then((result) => {
        if (active && result.thumbnail_url) setLoaded({ id: documentId, url: result.thumbnail_url })
      }).catch(() => {})
    }, { rootMargin: '200px' })
    observer.observe(node)
    return () => { active = false; observer.disconnect() }
  }, [documentId, platform, existingImage])
  const showImage = image && image !== failedUrl
  return <Link ref={mediaRef} to={to || `/article/${encodeURIComponent(item.document_id)}`}
    target={external ? '_blank' : undefined} rel={external ? 'noreferrer' : undefined} className={`mag-media mag-media--${kind} ${showImage ? 'has-image' : 'is-typographic'}`} aria-label={title(item)}>
    {showImage ? <img src={image} alt="" loading="lazy" onError={() => setFailedUrl(image)} /> : <span className="mag-media-icon" aria-hidden="true"><Icon /></span>}
  </Link>
}

function ArticleImage({ item }: { item: MagazineArticle }) {
  const image = articleImage(item)
  const [failedUrl, setFailedUrl] = useState<string | null>(null)
  if (!image || image === failedUrl) return null
  const sourceLabel = {
    spotify: 'Mở trên Spotify',
    youtube: 'Xem trên YouTube',
  }[item.platform || ''] || 'Xem bài gốc'
  return <figure>
    <img className={item.platform === 'spotify' ? 'mag-spotify-cover' : undefined} src={image} alt="" onError={() => setFailedUrl(image)} />
    {item.thumbnail_url ? item.url && <figcaption><a href={item.url} target="_blank" rel="noreferrer">{sourceLabel}</a></figcaption>
      : <figcaption>Ảnh <a href={item.image_source_url || undefined} target="_blank" rel="noreferrer">{item.image_credit}</a> · {item.image_license}</figcaption>}
  </figure>
}

function ArticleCard({ item, lead = false }: { item: MagazineArticle; lead?: boolean }) {
  return <article className={`mag-story ${lead ? 'is-lead' : ''} ${!articleImage(item) ? 'is-text-led' : ''}`}>
    <ArticleMedia item={item} />
    <div className="mag-story-body">
      <ArticleMeta item={item} />
      <h3><Link to={`/article/${encodeURIComponent(item.document_id)}`}>{title(item)}</Link></h3>
      {(item.summary || item.excerpt) && <p className="mag-story-excerpt">{item.summary || `“${item.excerpt}”`}</p>}
      <div className="mag-story-artists">{item.artists.slice(0, lead ? 5 : 3).map((artist) => <Link key={artist.id} to={`/artists/${encodeURIComponent(artist.id)}`}>{artist.name}</Link>)}</div>
    </div>
  </article>
}

function PeriodFilter({ days, onChange }: { days: number; onChange: (days: number) => void }) {
  return <div className="mag-period" role="group" aria-label="Khoảng thời gian">{[7, 30, 90].map((value) => <button key={value} aria-pressed={days === value} onClick={() => onChange(value)}>{value} ngày</button>)}</div>
}

function DataSection({ bundle, showId, days }: { bundle: MagazineBundle; showId: string; days: number }) {
  const navigate = useNavigate()
  const [sortBy, setSortBy] = useState<'documents' | 'name'>('documents')
  const chart = useMemo(() => ({
    color: ['#F24D3D'],
    tooltip: { trigger: 'axis', formatter: (params: { name: string; value: number }[]) => `${params[0]?.name || ''}<br/>${params[0]?.value || 0} tài liệu` },
    grid: { left: 34, right: 12, top: 20, bottom: 38 },
    xAxis: { type: 'category', data: bundle.daily.map((row) => row.date), axisLabel: { color: '#697077', hideOverlap: true, formatter: (value: string) => value.slice(5).replace('-', '/') }, axisTick: { show: false } },
    yAxis: { type: 'value', minInterval: 1, axisLabel: { color: '#697077' }, splitLine: { lineStyle: { color: '#dedbd4' } } },
    series: [{ type: 'bar', data: bundle.daily.map((row) => row.documents), barMaxWidth: 16, itemStyle: { borderRadius: [2, 2, 0, 0] } }],
  }), [bundle.daily])
  const filterBase = showId ? `show_id=${encodeURIComponent(showId)}&` : ''
  return <section className="mag-data" aria-labelledby="mag-data-title">
    <div className="mag-section-head"><div><h2 id="mag-data-title">Âm nhạc qua số liệu</h2><p>{number(bundle.total)} tài liệu có nguồn · {bundle.period.from} đến {bundle.period.to}</p></div><Link to={`/trends${showQuery(showId, days)}`}>Xem toàn bộ xu hướng <ArrowRight size={17} /></Link></div>
    <div className="mag-data-grid"><div className="mag-chart"><h3>Nhịp tin theo ngày xuất bản</h3><p>Chọn một cột để mở tài liệu của ngày đó.</p><EChart option={chart} height={255} onClick={(params) => { if (params.name) navigate(`/feed?${filterBase}days=${days}&date_from=${params.name}&date_to=${params.name}`) }} /></div>
      <div className="mag-ranking"><h3>Nghệ sĩ được nhắc trong nguồn</h3>{bundle.top_artists.length ? <ol>{bundle.top_artists.slice(0, 6).map((artist, index) => <li key={artist.id}><span>{String(index + 1).padStart(2, '0')}</span><Link to={`/feed?${filterBase}days=${days}&artist_id=${encodeURIComponent(artist.id)}`}>{artist.name}</Link><strong>{number(artist.documents)}</strong><div className="mag-bar-track"><span style={{ width: `${artist.documents / bundle.top_artists[0].documents * 100}%` }} /></div></li>)}</ol> : <p>Chưa có lượt nhắc trong kỳ.</p>}</div></div>
    <div className="mag-activity"><h3>Loại hoạt động được ghi nhận</h3><p>Nhóm suy từ loại quan hệ có bằng chứng; một tài liệu có thể thuộc nhiều nhóm.</p><div>{bundle.activity.length ? bundle.activity.map((kind) => <Link key={kind.name} to={`/feed?${filterBase}days=${days}&activity=${encodeURIComponent(kind.name)}`}><span>{kind.name}</span><strong>{number(kind.documents)} tài liệu</strong><ArrowUpRight size={15} /><i className="mag-activity-bar" style={{ width: `${kind.documents / bundle.activity[0].documents * 100}%` }} /></Link>) : <p>Chưa có hoạt động được ghi nhận trong kỳ.</p>}</div></div>
    {bundle.top_artists.length > 0 && <div className="mag-data-table"><div><h3>Bảng lượt nhắc nghệ sĩ</h3><p>Đếm tài liệu phân biệt theo ID trong kỳ; chọn tên để xem tin.</p></div><div className="mag-table-scroll"><table><thead><tr><th><button onClick={() => setSortBy('name')} aria-label="Sắp xếp theo tên nghệ sĩ">Nghệ sĩ {sortBy === 'name' ? '↑' : ''}</button></th><th><button onClick={() => setSortBy('documents')} aria-label="Sắp xếp theo số tài liệu">Tài liệu {sortBy === 'documents' ? '↓' : ''}</button></th></tr></thead><tbody>{[...bundle.top_artists].sort((a, b) => sortBy === 'name' ? a.name.localeCompare(b.name, 'vi') : b.documents - a.documents || a.name.localeCompare(b.name, 'vi')).slice(0, 20).map((artist) => <tr key={artist.id}><td><Link to={`/feed?${filterBase}days=${days}&artist_id=${encodeURIComponent(artist.id)}`}>{artist.name}</Link></td><td>{number(artist.documents)}</td></tr>)}</tbody></table></div></div>}
    <ScopeNote bundle={bundle} />
  </section>
}

export function MagazineHome() {
  const [params, setParams] = useSearchParams()
  const showId = params.get('show_id') || ''
  const days = [7, 30, 90].includes(Number(params.get('days'))) ? Number(params.get('days')) : 30
  const [reload, setReload] = useState(0)
  const state = useAsync(() => api.magazineArticles({ days, show_id: showId || undefined, limit: 12 }), [days, showId, reload])
  const setFilter = (key: string, value: string) => { const next = new URLSearchParams(params); if (value) next.set(key, value); else next.delete(key); setParams(next) }
  const bundle = state.data
  const pressCount = bundle?.platforms?.find((row) => row.platform === 'web')?.documents || 0
  return <div className="mag-page mag-home">
    <div className="mag-intro"><div><h1>Nhịp mới của <em>âm nhạc Việt.</em></h1><p>Theo dấu hoạt động của nghệ sĩ sau những sân khấu truyền hình, qua tài liệu và nguồn có thể đối chiếu.</p></div><button onClick={() => setReload((n) => n + 1)} disabled={state.loading} aria-label="Tải lại tin mới"><RotateCcw size={17} /> Tải lại</button></div>
    {bundle && <><ShowFilter shows={bundle.shows} value={showId} onChange={(value) => setFilter('show_id', value)} /><div className="mag-window"><span>Tin và hoạt động trong {days} ngày</span><PeriodFilter days={days} onChange={(value) => setFilter('days', String(value))} /></div>{bundle.roster_status === 'needs_review' && <p className="mag-roster-banner">Danh sách thí sinh trong đồ thị đang chờ kiểm tra. Tin dưới đây được lọc theo các liên kết hiện có.</p>}</>}
    {state.loading && !bundle ? <Loading label="Đang đọc tin nghệ sĩ…" /> : state.error ? <ErrorBox error={state.error} onRetry={() => setReload((n) => n + 1)} /> : bundle && <>
      <section className="mag-lead-section" aria-labelledby="mag-latest"><div className="mag-section-head"><div><h2 id="mag-latest">Tin mới nhất trong dữ liệu</h2><p>{bundle.items[0] ? `Nguồn xuất bản gần nhất: ${date(bundle.items[0].published_at)}` : 'Chưa có ngày xuất bản trong kỳ'}</p></div><Link to={`/feed${showQuery(showId, days)}`}>Đọc tất cả tin <ArrowRight size={17} /></Link></div>
        {bundle.items.length ? <div className="mag-lead-grid"><ArticleCard item={bundle.items[0]} lead /><div className="mag-secondary-stories">{bundle.items.slice(1, 4).map((item) => <ArticleCard key={item.document_id} item={item} />)}</div></div> : <div className="mag-empty"><h3>Chưa có tin trong khoảng đang xem</h3><p>Thử chọn 90 ngày hoặc một show khác. Những liên kết tham gia chương trình hiện cũng đang được đối chiếu.</p></div>}
      </section>
      <section className="mag-activity-section" aria-labelledby="mag-activity-title"><div className="mag-section-head"><div><h2 id="mag-activity-title">Hoạt động nghệ sĩ</h2><p>Các tài liệu mới tiếp theo trong kỳ</p></div><Link to={`/artists${showQuery(showId, days)}`}>Xem nghệ sĩ <ArrowRight size={17} /></Link></div><div className="mag-story-row">{bundle.items.slice(4, 8).map((item) => <ArticleCard key={item.document_id} item={item} />)}{bundle.items.length > 0 && bundle.items.length < 5 && <p className="mag-small-empty">Chưa có thêm tin để hiển thị ở mục này.</p>}</div></section>
      <section className="mag-digest"><div><h2>Chuyển động trong kỳ</h2><p>Trong {days} ngày qua, nguồn đã thu thập có <strong>{number(bundle.total)} tài liệu</strong> liên quan đến phạm vi nghệ sĩ đang xem{bundle.total > 0 ? (pressCount > 0 ? <>, trong đó có <Link to={`/feed?days=${days}${showId ? `&show_id=${encodeURIComponent(showId)}` : ''}&platform=web`}>{number(pressCount)} bài báo chí & trang tin</Link></> : ' (hiện chưa có bài báo chí trong khoảng ngày này)') : ''}. {bundle.top_artists[0] ? <><Link to={`/feed?days=${days}${showId ? `&show_id=${showId}` : ''}&artist_id=${bundle.top_artists[0].id}`}>{bundle.top_artists[0].name}</Link> xuất hiện trong {number(bundle.top_artists[0].documents)} tài liệu.</> : 'Chưa có nghệ sĩ được ghi nhận trong kỳ.'} Đây là số quan sát được trong tập nguồn, không phải kết luận về thị trường.</p></div><Link to={`/trends${showQuery(showId, days)}`}>Đọc xu hướng <ArrowRight size={18} /></Link></section>
      <DataSection bundle={bundle} showId={showId} days={days} />
      <section className="mag-discover"><h2>Đi sâu vào câu chuyện</h2><div><Link to="/explain">Vì sao liên quan? <ArrowUpRight size={19} /></Link><Link to="/ask">Hỏi đáp có nguồn <ArrowUpRight size={19} /></Link><Link to="/network">Khám phá mạng âm nhạc <ArrowUpRight size={19} /></Link></div></section>
    </>}
  </div>
}

const FEED_PAGE_SIZE = 20

function FeedPagination({ page, total, onPage }: { page: number; total: number; onPage: (page: number) => void }) {
  if (total < 2) return null

  let slots: (number | string)[]
  if (total <= 7) slots = Array.from({ length: total }, (_, index) => index + 1)
  else if (page <= 4) slots = [1, 2, 3, 4, 5, 'end-gap', total]
  else if (page >= total - 3) slots = [1, 'start-gap', total - 4, total - 3, total - 2, total - 1, total]
  else slots = [1, 'start-gap', page - 1, page, page + 1, 'end-gap', total]

  return <nav className="mag-pagination" aria-label="Phân trang tin">
    <button type="button" className="mag-pagination-step" aria-label="Trang trước" disabled={page === 1} onClick={() => onPage(page - 1)}>
      <ChevronLeft size={16} aria-hidden="true" /><span>Trước</span>
    </button>
    {slots.map((slot) => typeof slot === 'number' ? (
      <button key={slot} type="button" aria-label={`Trang ${slot}`} aria-current={slot === page ? 'page' : undefined} onClick={() => onPage(slot)}>{number(slot)}</button>
    ) : <span key={slot} className="mag-pagination-gap" aria-hidden="true">…</span>)}
    <button type="button" className="mag-pagination-step" aria-label="Trang sau" disabled={page === total} onClick={() => onPage(page + 1)}>
      <span>Sau</span><ChevronRight size={16} aria-hidden="true" />
    </button>
  </nav>
}

export function MagazineFeed() {
  const [params, setParams] = useSearchParams()
  const [sourceInput, setSourceInput] = useState(params.get('source') || '')
  const debouncedSource = useDebounced(sourceInput)
  const sourceFilter = sourceInput ? debouncedSource : ''
  const [reload, setReload] = useState(0)
  const days = [7, 30, 90].includes(Number(params.get('days'))) ? Number(params.get('days')) : 30
  const showId = params.get('show_id') || ''
  const artistId = params.get('artist_id') || ''
  const activity = params.get('activity') || ''
  const platform = params.get('platform') || ''
  const dateFrom = params.get('date_from') || ''
  const dateTo = params.get('date_to') || ''
  const rawOffset = Number(params.get('offset'))
  const offset = Number.isSafeInteger(rawOffset) && rawOffset > 0 ? Math.floor(rawOffset / FEED_PAGE_SIZE) * FEED_PAGE_SIZE : 0
  const state = useAsync(() => api.magazineArticles({ days, show_id: showId || undefined, artist_id: artistId || undefined, activity: activity || undefined, platform: platform || undefined, source: sourceFilter || undefined, date_from: dateFrom || undefined, date_to: dateTo || undefined, offset, limit: FEED_PAGE_SIZE }), [days, showId, artistId, activity, platform, sourceFilter, dateFrom, dateTo, offset, reload])
  const people = useAsync(() => api.magazineArtists(showId || undefined), [showId])
  const update = (key: string, value: string) => { const next = new URLSearchParams(params); if (value) next.set(key, value); else next.delete(key); if (key !== 'offset') next.delete('offset'); setParams(next) }
  const bundle = state.data
  return <div className="mag-page mag-feed"><div className="mag-page-heading"><h1>Tin & hoạt động</h1><p>Chọn show, nghệ sĩ và nguồn để theo dõi những tài liệu đã có nguồn.</p></div>
    <div className="mag-filter-grid"><label>Show<select value={showId} onChange={(e) => update('show_id', e.target.value)}><option value="">Tất cả 9 show</option>{bundle?.shows.map((show) => <option value={show.id} key={show.id}>{show.name}</option>)}</select></label><label>Nghệ sĩ<select value={artistId} onChange={(e) => update('artist_id', e.target.value)}><option value="">Tất cả nghệ sĩ</option>{people.data?.map((artist) => <option value={artist.id} key={artist.id}>{artist.name}</option>)}</select></label><label>Loại nguồn<select value={platform} onChange={(e) => update('platform', e.target.value)}><option value="">Mọi loại nguồn</option><option value="web">Báo chí & trang tin</option><option value="youtube">YouTube</option><option value="spotify">Spotify</option></select></label><label>Khoảng xem<select value={days} onChange={(e) => update('days', e.target.value)}><option value={7}>7 ngày</option><option value={30}>30 ngày</option><option value={90}>90 ngày</option></select></label><label>Nguồn chứa tên<input value={sourceInput} onChange={(e) => setSourceInput(e.target.value)} placeholder="Báo hoặc kênh" /></label><label>Loại hoạt động<select value={activity} onChange={(e) => update('activity', e.target.value)}><option value="">Mọi hoạt động</option>{['Tác phẩm','Hợp tác','Biểu diễn','Chương trình','Tranh chấp','Thương hiệu','Hoạt động khác'].map((name) => <option key={name}>{name}</option>)}</select></label><label>Từ ngày<input type="date" value={dateFrom} onChange={(e) => update('date_from', e.target.value)} /></label><label>Đến ngày<input type="date" value={dateTo} onChange={(e) => update('date_to', e.target.value)} /></label>
      <button type="button" className="mag-filter-reset" disabled={!params.size && !sourceInput} onClick={() => {
        setSourceInput('')
        setParams({})
      }}><RotateCcw size={15} aria-hidden="true" />Đặt lại bộ lọc</button>
    </div>
    {state.loading && !bundle ? <Loading label="Đang lấy tin…" /> : state.error ? <ErrorBox error={state.error} onRetry={() => setReload((n) => n + 1)} /> : bundle && <><div className="mag-results-line"><strong>{number(bundle.total)} tài liệu</strong><span>{bundle.period.from} — {bundle.period.to}</span></div>{bundle.items.length ? <div className="mag-feed-list">{bundle.items.map((item) => <ArticleCard key={item.document_id} item={item} />)}</div> : <div className="mag-empty"><h2>Chưa có tin phù hợp</h2><p>Thử mở rộng ngày hoặc bỏ bớt bộ lọc.</p></div>}<FeedPagination
      page={Math.min(Math.floor(offset / FEED_PAGE_SIZE) + 1, Math.ceil(bundle.total / FEED_PAGE_SIZE))}
      total={Math.ceil(bundle.total / FEED_PAGE_SIZE)}
      onPage={(page) => update('offset', page === 1 ? '' : String((page - 1) * FEED_PAGE_SIZE))}
    /><ScopeNote bundle={bundle} /></>}
  </div>
}

export function MagazineTrends() {
  const [params, setParams] = useSearchParams()
  const days = [7, 30, 90].includes(Number(params.get('days'))) ? Number(params.get('days')) : 30
  const showId = params.get('show_id') || ''
  const state = useAsync(() => api.magazineArticles({ days, show_id: showId || undefined, limit: 1 }), [days, showId])
  const update = (key: string, value: string) => { const next = new URLSearchParams(params); if (value) next.set(key, value); else next.delete(key); setParams(next) }
  return <div className="mag-page mag-trends"><div className="mag-page-heading"><h1>Xu hướng qua tài liệu</h1><p>Nhịp xuất bản và hoạt động được ghi nhận trong các nguồn của dự án.</p></div>{state.data && <><ShowFilter shows={state.data.shows} value={showId} onChange={(value) => update('show_id', value)} /><PeriodFilter days={days} onChange={(value) => update('days', String(value))} /></>}{state.loading && !state.data ? <Loading /> : state.error ? <ErrorBox error={state.error} /> : state.data && <DataSection bundle={state.data} showId={showId} days={days} />}</div>
}

export function MagazineArticlePage() {
  const { id = '' } = useParams()
  const [params] = useSearchParams()
  const artistId = params.get('artist_id') || undefined
  const state = useAsync(() => api.magazineArticle(id, artistId), [id, artistId])
  const fromVideos = new URLSearchParams(params.get('archive') || '').get('section') === 'videos'
  const archiveUrl = artistId ? `/artists/${encodeURIComponent(artistId)}?${params.get('archive') || 'section=articles'}` : '/feed'
  const item = state.data
  return <div className="mag-page mag-article-page"><Link to={archiveUrl} className="mag-back">{artistId ? (fromVideos ? '← MV & video của nghệ sĩ' : '← Bài báo của nghệ sĩ') : '← Tất cả tin'}</Link>{state.loading ? <Loading /> : state.error ? <ErrorBox error={state.error} /> : item && <article>
    <ArticleMeta item={item} /><h1>{title(item)}</h1>
    {item.summary && <p className="mag-article-summary">{item.summary}</p>}
    <div className="mag-detail-layout"><div><ArticleImage item={item} /></div>
      {!!item.context?.length && <aside className="mag-detail-context"><h2>{item.platform === 'web' ? 'Trong bài này' : 'Về tác phẩm'}</h2>
        {item.context.map((entry, index) => <div key={index}><span>{entry.role}</span><Link to={`/artists/${encodeURIComponent(entry.artist_id)}`}>{entry.name}</Link>{entry.related_name && <small>{entry.related_name}</small>}{entry.relation_id && <a href="#evidence">Xem bằng chứng</a>}</div>)}
      </aside>}
    </div>
    <section id="evidence"><h2>Nguồn và bằng chứng</h2>{!item.relations.length && <p>Chưa có quan hệ được duyệt từ bài này.</p>}
      <ul className="mag-article-evidence">{item.relations.map((rel) => <li key={JSON.stringify([rel.relation_id, rel.artist_id, rel.quote])}><p><Link to={`/artists/${encodeURIComponent(rel.artist_id)}`}>{rel.artist_name}</Link> · {RELATION_LABEL[rel.relation] || rel.relation} · {rel.related_name}</p>{rel.quote && <blockquote>“{rel.quote}”</blockquote>}</li>)}</ul>
      {item.url && <a className="mag-source-link" href={item.url} target="_blank" rel="noreferrer">Đọc tài liệu gốc <ExternalLink size={17} /></a>}
    </section>
    {!!item.related_articles?.length && <section><h2>Đọc tiếp</h2><div className="mag-related-list">{item.related_articles.map((related) => <div key={related.document_id}><p>{related.reason}</p><Link to={`/article/${encodeURIComponent(related.document_id)}${artistId ? `?${params}` : ''}`}>{title(related)}</Link><small>{related.source} · {date(related.published_at)}</small></div>)}</div></section>}
    <p className="mag-scope-note">Ngày trên trang là ngày xuất bản; ngày thu thập: {date(item.collected_at)}. Quan hệ tham gia show có thể đang chờ kiểm tra.</p>
  </article>}</div>
}

export function MagazineArtists() {
  const [params, setParams] = useSearchParams()
  const showId = params.get('show_id') || ''
  const shows = useAsync(api.magazineShows, [])
  const artists = useAsync(() => api.magazineArtists(showId || undefined), [showId])
  return <div className="mag-page mag-artists"><div className="mag-page-heading"><h1>Nghệ sĩ từ các show</h1><p>Danh sách dựa trên quan hệ thí sinh trong đồ thị; trạng thái xác minh được hiển thị cho từng người.</p></div>{shows.data && <ShowFilter shows={shows.data} value={showId} onChange={(value) => { const next = new URLSearchParams(); if (value) next.set('show_id', value); setParams(next) }} />}{artists.loading ? <Loading /> : artists.error ? <ErrorBox error={artists.error} /> : <><p className="mag-results-line"><strong>{number(artists.data?.length || 0)} nghệ sĩ</strong></p><div className="mag-artist-list">{artists.data?.map((artist) => <Link key={artist.id} to={`/artists/${encodeURIComponent(artist.id)}`}><strong>{artist.name}</strong><span>{shows.data?.filter((show) => artist.shows.includes(show.id)).map((show) => show.name).join(' · ')}</span><small>{artist.verified_shows.length ? 'Có liên kết đã xác nhận' : 'Liên kết tham gia chờ kiểm tra'}</small><ArrowUpRight size={18} /></Link>)}</div></>}</div>
}

const profileLabels = {
  stage_name: 'Nghệ danh', legal_name: 'Tên thật', birth_date: 'Ngày sinh',
  hometown: 'Quê quán / nơi sinh', role: 'Vai trò', aliases: 'Tên gọi khác',
}
const videoKinds = {
  official_mv: 'MV chính thức', lyric: 'Lyric video', performance: 'Biểu diễn',
  interview: 'Phỏng vấn', other: 'Video liên quan',
}
const videoRoles = {
  performer: 'Thể hiện', composer: 'Sáng tác', producer: 'Sản xuất',
  featured: 'Góp giọng', mentioned: 'Được nhắc đến',
}

function ArtistFacts({ profile }: { profile: MagazineProfile }) {
  return <dl className="mag-profile-facts">
    {Object.entries(profileLabels).map(([key, label]) => {
      const field = profile.fields[key]
      return <div key={key}>
        <dt>{label}</dt>
        <dd>{field.values.length ? field.values.map((claim) =>
          <div key={JSON.stringify(claim)}>
            <strong>{key === 'birth_date' && /^\d{4}-\d{2}-\d{2}$/.test(claim.value) ? date(claim.value) : claim.value}</strong>
            {' · '}<a href={claim.source_url} target="_blank" rel="noreferrer">Nguồn{claim.verified_at ? ` · ${date(claim.verified_at)}` : ''}</a>
          </div>
        ) : field.status === 'needs_review' ? 'Đang chờ đối chiếu' : 'Chưa có dữ liệu'}
        {field.history.some((claim) => !field.values.includes(claim)) && <details>
          <summary>Lịch sử nguồn</summary>
          <ul>{field.history.filter((claim) => !field.values.includes(claim)).map((claim) => <li key={JSON.stringify(claim)}>
            {claim.value} · <a href={claim.source_url} target="_blank" rel="noreferrer">Nguồn</a>
            {claim.verified_at && ` · ${date(claim.verified_at)}`}
            {claim.valid_from && ` · từ ${date(claim.valid_from)}`}
            {claim.valid_to && ` · đến ${date(claim.valid_to)}`}
          </li>)}</ul>
        </details>}</dd>
      </div>
    })}
  </dl>
}

function ArtistArchive({ id, section }: { id: string; section: 'articles' | 'videos' }) {
  const [params, setParams] = useSearchParams()
  const videos = section === 'videos'
  const keys = videos ? ['q', 'channel', 'kind', 'role', 'work_id', 'date_from', 'date_to'] : ['q', 'source', 'date_from', 'date_to']
  const filters = Object.fromEntries(keys.map((key) => [key, params.get(key) || undefined]))
  const [archive, setArchive] = useState<MagazineArchive>()
  const [error, setError] = useState<unknown>()
  const [pending, setPending] = useState(false)
  const [attempt, retry] = useState(0)
  const first = useAsync(() => api.magazineArchive(id, section, filters), [id, section, filters, attempt])
  const data = archive || first.data

  function update(values: Record<string, string>) {
    const next = new URLSearchParams(params)
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value)
      else next.delete(key)
    }
    setParams(next)
  }

  async function loadMore() {
    const cursor = data?.next_cursor
    if (!cursor || pending) return
    setPending(true)
    setError(undefined)
    try {
      const next = await api.magazineArchive(id, section, { ...filters, cursor })
      const items = new Map(data.items.map((item) => [item.document_id, item]))
      next.items.forEach((item) => items.set(item.document_id, item))
      setArchive({ ...next, items: [...items.values()] })
    } catch (failure) {
      setError(failure)
    } finally {
      setPending(false)
    }
  }

  const select = (name: string, label: string, choices: Record<string, string>) => <label>
    {label}<select name={name} defaultValue={filters[name] || ''}>
      <option value="">Tất cả</option>
      {Object.entries(choices).map(([key, value]) => <option key={key} value={key}>{value}</option>)}
    </select>
  </label>

  return <section aria-label={videos ? 'MV và video' : 'Bài báo'}>
    <form className="mag-profile-filters" onSubmit={(event) => {
      event.preventDefault()
      const values = Object.fromEntries(new FormData(event.currentTarget)) as Record<string, string>
      update({ ...values, q: values.q.trim() })
    }}>
      <div className="mag-profile-search">
        <label>Từ khóa<input name="q" type="search" defaultValue={filters.q} placeholder={videos ? 'Tiêu đề hoặc tác phẩm' : 'Tiêu đề hoặc nội dung'} /></label>
        <button type="submit">Áp dụng</button>
      </div>
      <details className="mag-profile-filter-details">
        <summary>Bộ lọc{Object.entries(filters).some(([key, value]) => key !== 'q' && value) ? ' · đang áp dụng' : ''}</summary>
        <div>
          <label>{videos ? 'Kênh' : 'Nguồn báo'}<input name={videos ? 'channel' : 'source'} defaultValue={filters[videos ? 'channel' : 'source']} /></label>
          {videos && select('kind', 'Loại video', videoKinds)}
          {videos && select('role', 'Vai trò', videoRoles)}
          <label>Từ ngày<input name="date_from" type="date" defaultValue={filters.date_from} /></label>
          <label>Đến ngày<input name="date_to" type="date" defaultValue={filters.date_to} /></label>
        </div>
      </details>
      {Object.values(filters).some(Boolean) && <Link to={`?section=${section}`}>Xóa bộ lọc</Link>}
    </form>
    {videos && <p className="mag-scope-note">Lọc theo ngày phát hành nếu có, hoặc ngày đăng video.</p>}
    {first.loading ? <Loading /> : first.error ? <div role="alert"><ErrorBox error={first.error} /><button onClick={() => retry(attempt + 1)}>Thử lại</button></div> : data && <>
      <div className="mag-profile-counts" aria-live="polite">
        <strong>{number(data.total)} {videos ? 'video' : 'bài báo'}</strong>
        {data.stats && <>
          {data.stats.official_mvs > 0
            ? <button type="button" onClick={() => update({ kind: 'official_mv' })}>{number(data.stats.official_mvs)} MV chính thức</button>
            : <span>0 MV chính thức</span>}
          <details><summary>{number(data.stats.works)} tác phẩm</summary>
            {data.works?.length ? <ul>{data.works.map((work) => <li key={work.id}>
              <button type="button" onClick={() => update({ work_id: work.id })}>{work.name}</button>
            </li>)}</ul> : <p>Chưa có video gắn với tác phẩm đã xác định.</p>}
          </details>
        </>}
      </div>
      {filters.work_id && <p><button type="button" onClick={() => update({ work_id: '' })}>Bỏ lọc tác phẩm</button></p>}
      {data.total ? <ul className="mag-profile-results">{data.items.map((item) => {
        const detail = new URLSearchParams({ artist_id: id, archive: params.toString() })
        const articleUrl = `/article/${encodeURIComponent(item.document_id)}?${detail}`
        const videoUrl = videos ? item.url : null
        return <li key={item.document_id}>
          <ArticleMedia item={item} to={videoUrl || articleUrl} external={Boolean(videoUrl)} />
          <div>
            <p>{item.source || 'Chưa rõ nguồn'} · {item.release_date ? `Phát hành ${date(item.release_date)}` : date(item.published_at)}</p>
            <h3>{videos && item.url
              ? <a href={item.url} target="_blank" rel="noreferrer">{title(item)} <ArrowUpRight size={16} /></a>
              : <Link to={articleUrl}>{title(item)}</Link>}</h3>
            {item.video_type && <p>{videoKinds[item.video_type as keyof typeof videoKinds]} · {item.roles?.map((role) => videoRoles[role as keyof typeof videoRoles]).join(', ')}
              {item.video_source_url && <> · <a href={item.video_source_url} target="_blank" rel="noreferrer">Nguồn phân loại</a></>}
            </p>}
            {!!item.works?.length && <p>{item.works.map((work) => work.name).join(' · ')}</p>}
            {item.summary && <p>{item.summary}</p>}
            {!item.summary && item.excerpt && <p>“{item.excerpt}”</p>}
          </div>
          {videos && item.relations.length > 0 && <Link className="mag-profile-source" to={`${articleUrl}#evidence`}>Bằng chứng</Link>}
          {!videos && item.url && <a className="mag-profile-source" href={item.url} target="_blank" rel="noreferrer">Nguồn gốc <ArrowUpRight size={14} /></a>}
        </li>
      })}</ul> : <p className="mag-small-empty">{Object.values(filters).some(Boolean) ? 'Không có kết quả khớp bộ lọc.' : 'Chưa có dữ liệu.'}</p>}
      {error && <div role="alert"><ErrorBox error={error} /></div>}
      {data.next_cursor && <button className="mag-profile-more" type="button" disabled={pending} onClick={loadMore}>
        {pending ? 'Đang tải…' : error ? 'Thử tải lại' : 'Tải thêm'}
      </button>}
    </>}
  </section>
}

export function MagazineArtistPage() {
  const { id = '' } = useParams()
  const [params] = useSearchParams()
  const [attempt, retry] = useState(0)
  const legacy = import.meta.env.VITE_ARTIST_ARCHIVE === 'false'
  const state = useAsync(() => legacy ? Promise.resolve(null) : api.magazineProfile(id), [id, legacy, attempt])
  const profile = state.data
  const requested = params.get('section')
  const section = requested === 'articles' || requested === 'videos' ? requested : 'profile'
  if (legacy) return <LegacyArtistPage />
  return <div className="mag-page mag-artist-page">
    <Link to="/artists" className="mag-back">← Nghệ sĩ</Link>
    {state.loading ? <Loading /> : state.error instanceof ApiError && state.error.status === 404
      ? <div className="mag-empty"><h1>Không tìm thấy nghệ sĩ</h1></div>
      : state.error ? <div role="alert"><ErrorBox error={state.error} /><button onClick={() => retry(attempt + 1)}>Thử lại</button></div>
        : profile && <>
          <div className="mag-page-heading"><h1>{profile.name}</h1></div>
          <div className="mag-profile-overview">
            <ul>
              {profile.verification_status && <li>Hồ sơ đồ thị · {profile.verification_status}</li>}{profile.shows.map((show) => <li key={show.id}>{show.name} · {profile.verified_shows.includes(show.id) ? 'Đã xác nhận' : 'Chờ kiểm tra'}</li>)}</ul>
            <Link to={`/entity/${encodeURIComponent(id)}`}>Xem mạng quan hệ <ArrowRight size={16} /></Link>
          </div>
          <nav className="mag-profile-tabs" aria-label="Nội dung hồ sơ">
            {Object.entries({ profile: 'Hồ sơ', articles: 'Bài báo', videos: 'MV & video' }).map(([key, label]) =>
              <Link key={key} to={key === 'profile' ? '?' : `?section=${key}`} aria-current={section === key ? 'page' : undefined}>{label}</Link>
            )}
          </nav>
          {section === 'profile' ? <>
            {profile.updated_at && <p className="mag-scope-note">Nguồn xác minh gần nhất · {date(profile.updated_at)}</p>}
            <ArtistFacts profile={profile} />
          </> : <ArtistArchive key={`${id}:${params}`} id={id} section={section} />}
        </>}
  </div>
}

function LegacyArtistPage() {
  const { id = '' } = useParams()
  const artists = useAsync(() => api.magazineArtists(), [])
  const state = useAsync(() => api.magazineArticles({ days: 90, artist_id: id, limit: 50 }), [id])
  const artist = artists.data?.find((row) => row.id === id)
  const shows = state.data?.shows.filter((show) => artist?.shows.includes(show.id)) || []
  return <div className="mag-page mag-artist-page"><Link to="/artists" className="mag-back">← Nghệ sĩ</Link>{state.loading || artists.loading ? <Loading /> : state.error || artists.error ? <ErrorBox error={state.error || artists.error} /> : !artist ? <div className="mag-empty"><h1>Không tìm thấy nghệ sĩ</h1><p>Người này chưa có liên kết thí sinh trong 9 show.</p></div> : <><div className="mag-page-heading"><h1>{artist.name}</h1><p>{shows.map((show) => show.name).join(' · ') || 'Chưa rõ show'}</p></div><p className="mag-scope-note">{artist.verified_shows.length ? 'Một số liên kết tham gia đã xác nhận.' : 'Liên kết tham gia show đang chờ kiểm tra.'} Trong 90 ngày: {number(state.data?.total || 0)} tài liệu có nguồn.</p><div className="mag-profile-actions"><Link to={`/feed?days=90&artist_id=${encodeURIComponent(id)}`}>Xem mọi tin <ArrowRight size={16} /></Link><Link to={`/entity/${encodeURIComponent(id)}`}>Xem mạng quan hệ <ArrowRight size={16} /></Link></div><h2 className="mag-subhead">Hoạt động gần đây</h2>{state.data?.items.length ? <div className="mag-feed-list">{state.data.items.map((item) => <ArticleCard key={item.document_id} item={item} />)}</div> : <p className="mag-small-empty">Chưa có tài liệu mới trong 90 ngày.</p>}</>}</div>
}
