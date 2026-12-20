import { ArrowRight, ArrowUpRight, ChevronLeft, ChevronRight, ExternalLink, FileText, Newspaper, RotateCcw } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Cover } from '../components/Cover'
import { fold } from '../labels'
import { Navigate, Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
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
  const rail=useRef<HTMLDivElement>(null)
  const [ends,setEnds]=useState([true,false])
  useEffect(()=>{
    const box=rail.current!
    function sync(){setEnds([box.scrollLeft<2,box.scrollLeft+box.clientWidth>=box.scrollWidth-2])}
    const observer=new ResizeObserver(sync)
    observer.observe(box)
    const active=box.querySelector<HTMLElement>('[aria-pressed=true]')
    if(active)box.scrollBy({left:active.getBoundingClientRect().left-box.getBoundingClientRect().left-(box.clientWidth-active.offsetWidth)/2})
    box.addEventListener('scroll',sync)
    sync()
    return ()=>{observer.disconnect();box.removeEventListener('scroll',sync)}
  },[shows,value])
  function scroll(direction:number){rail.current?.scrollBy({left:direction*rail.current.clientWidth*.78})}
  return <div className="show-rail"><button aria-label="Chương trình trước" disabled={ends[0]} onClick={()=>scroll(-1)}><ChevronLeft/></button><div ref={rail} className="mag-show-filter" role="group" aria-label="Lọc theo chương trình">
    <button aria-pressed={!value} onClick={() => onChange('')}>Tất cả show</button>
    {shows.map((show) => <button key={show.id} aria-pressed={value === show.id} onClick={() => onChange(show.id)}>{show.name}</button>)}
  </div><button aria-label="Chương trình sau" disabled={ends[1]} onClick={()=>scroll(1)}><ChevronRight/></button></div>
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

const periods = [[1,'1 ngày'],[7,'1 tuần'],[30,'1 tháng'],[365,'1 năm']] as const
function Overview({showId}:{showId:string}){
  const [params,set]=useSearchParams()
  const days=[1,7,30,90,365].includes(Number(params.get('days')))?Number(params.get('days')):30
  const from=params.get('date_from')||'',to=params.get('date_to')||''
  const [custom,toggle]=useState(!!from)
  // Publication dates have day precision. Include yesterday and today's partial data.
  const sinceYesterday=days===1&&!from&&!to
  const windowDays=sinceYesterday?2:days
  const state=useAsync(()=>api.magazineOverview({show_id:showId,days:windowDays,date_from:from,date_to:to}),[showId,windowDays,from,to])
  useEffect(()=>{if(location.hash==='#am-nhac-qua-so-lieu')document.getElementById('am-nhac-qua-so-lieu')?.scrollIntoView()},[])
  return <section className="mag-data" id="am-nhac-qua-so-lieu"><div className="mag-section-head"><h2>Xu hướng</h2>
    <div className="radar-chips">{periods.map(([d,label])=><button key={d} aria-pressed={!custom&&days===d} onClick={()=>{toggle(false);set({show_id:showId,days:String(d)})}}>{label}</button>)}
    <button aria-pressed={custom} onClick={()=>toggle(true)}>Tùy chọn</button></div></div>
    {custom&&<form className="radar-chips" onSubmit={e=>{
      e.preventDefault()
      const values=new FormData(e.currentTarget)
      set({show_id:showId,date_from:String(values.get('from')),date_to:String(values.get('to'))})
    }}>Từ <input aria-label="Từ ngày" name="from" type="date" defaultValue={from} required/> đến <input aria-label="Đến ngày" name="to" type="date" defaultValue={to} required/><button>Áp dụng</button></form>}
    {state.loading?<Loading/>:state.error?<ErrorBox error={state.error}/>:state.data&&<DataSection bundle={state.data} showId={showId} sinceYesterday={sinceYesterday}/>}
  </section>
}

function DataSection({bundle,showId,sinceYesterday}:{sinceYesterday:boolean;bundle:Awaited<ReturnType<typeof api.magazineOverview>>;showId:string}){
  const ranking=bundle.ranking
  const days=bundle.period.days
  const bins=useMemo(()=>{
    if(days===1)return (bundle.platforms??[]).map(p=>({label:p.platform,params:'platform='+p.platform,documents:p.documents}))
    const groups=new Map<string,typeof bundle.daily>()
    bundle.daily.forEach((d,i)=>{
      const k=days>180?d.date.slice(0,7):days>60?String(Math.floor(i/7)):d.date
      if(!groups.has(k))groups.set(k,[])
      groups.get(k)!.push(d)
    })
    return Array.from(groups.values(),rows=>({label:days>180?rows[0].date.slice(0,7):date(rows[0].date),params:'date_from='+rows[0].date+'&date_to='+rows.at(-1)!.date,documents:rows.reduce((n,r)=>n+r.documents,0)}))
  },[bundle,days])
  const navigate = useNavigate()
  const [sortBy, setSortBy] = useState<'documents' | 'name'>('documents')
  const chart = useMemo(() => ({
    color: ['#F24D3D'],
    tooltip: { trigger: 'axis', formatter: (params: { name: string; value: number }[]) => `${params[0]?.name || ''}<br/>${params[0]?.value || 0} tài liệu` },
    grid: { left: 34, right: 12, top: 20, bottom: 38 },
    xAxis: { type: 'category', data: bins.map(row=>row.label), axisLabel: { color: '#697077', hideOverlap: true, formatter: (value:string)=>value }, axisTick: { show: false } },
    yAxis: { type: 'value', minInterval: 1, axisLabel: { color: '#697077' }, splitLine: { lineStyle: { color: '#dedbd4' } } },
    series: [{ type: 'bar', data: bins.map(row=>row.documents), barMaxWidth: 16, itemStyle: { borderRadius: [2, 2, 0, 0] } }],
  }), [bins])
  const base=showId?'show_id='+encodeURIComponent(showId)+'&':''
  const filterBase=base+'date_from='+bundle.period.from+'&date_to='+bundle.period.to+'&'
  const titles:Record<string,string>={documents:'Tài liệu',active:'Nghệ sĩ hoạt động',songs:'Tác phẩm',pairs:'Cặp hợp tác'}
  const leaders=bundle.ranking.filter(a=>a.documents===bundle.ranking[0]?.documents)
  return <div>
    <div className="period-brief"><h3>Điểm nhấn trong kỳ</h3>
      <p>{date(bundle.period.from)} – {date(bundle.period.to)} · {number(bundle.total)} tài liệu, {bundle.metrics.active} nghệ sĩ có hoạt động được ghi nhận. {leaders.length?leaders.slice(0,4).map(a=>a.name).join(', ')+(leaders.length>4?' và '+(leaders.length-4)+' người khác':'')+' dẫn đầu với '+leaders[0].documents+' hoạt động.':'Chưa đủ dữ liệu để xếp hạng hoạt động.'}</p>
      <small>{sinceYesterday&&'Từ 00:00 hôm qua đến hiện tại (giờ Việt Nam). Số liệu hôm nay có thể chưa đầy đủ. '}So với {date(bundle.previous_period.from)} – {date(bundle.previous_period.to)}. Tính theo ngày đăng nguồn, mỗi vai trò trên một tác phẩm hoặc sự kiện được đếm một lần. {bundle.daily.filter(d=>d.documents).length}/{days} ngày có tài liệu. Ngày trống có thể do thiếu nguồn.</small>
    </div>
    <div className="period-metrics">{Object.entries(titles).map(([key,label])=>{
      const n=bundle.metrics[key],old=bundle.previous[key],delta=n-old
      return <Link key={key} to={'/feed?'+filterBase+(key==='documents'?'':'metric='+key)}>{label} ↗<strong>{number(n)}</strong><small>{delta>0?'+':''}{old?(delta*100/old).toLocaleString("vi-VN",{maximumFractionDigits:1})+'%':delta+' so với kỳ trước'}</small></Link>
    })}</div>
    <div className="mag-data-grid"><div className="mag-chart"><h3>Nhịp tin theo {days===1?'nguồn':days<=60?'ngày':days<=180?'tuần':'tháng'}</h3><p>Chọn một cột để đọc tài liệu.</p><EChart option={chart} height={255} onClick={p=>{
      const bin=bins.find(b=>b.label===p.name)
      if(bin)navigate('/feed?'+(days===1?filterBase:base)+bin.params)
    }}/></div>
    <div className="mag-ranking"><h3>Hoạt động nổi bật</h3>
    <ol>{ranking.slice(0,6).map(a=><li key={a.id}><span>{ranking.findIndex(x=>x.documents===a.documents)+1}</span><Link to={'/feed?'+filterBase+'artist_id='+a.id+'&metric=active'}>{a.name}</Link><strong>{a.documents}</strong><div className="mag-bar-track"><span style={{width:(100*a.documents/ranking[0].documents)+'%'}}/></div></li>)}</ol></div></div>
    <div className="mag-activity"><h3>Loại hoạt động được ghi nhận</h3><p>Nhóm suy từ loại quan hệ có bằng chứng; một tài liệu có thể thuộc nhiều nhóm.</p><div>{bundle.activity.length ? bundle.activity.map((kind) => <Link key={kind.name} to={`/feed?${filterBase}days=${days}&activity=${encodeURIComponent(kind.name)}`}><span>{kind.name}</span><strong>{number(kind.documents)} tài liệu</strong><ArrowUpRight size={15} /><i className="mag-activity-bar" style={{ width: `${kind.documents / bundle.activity[0].documents * 100}%` }} /></Link>) : <p>Chưa có hoạt động được ghi nhận trong kỳ.</p>}</div></div>
    {bundle.top_artists.length > 0 && <div className="mag-data-table"><div><h3>Bảng lượt nhắc nghệ sĩ</h3><p>Đếm tài liệu phân biệt theo ID trong kỳ; chọn tên để xem tin.</p></div><div className="mag-table-scroll"><table><thead><tr><th><button onClick={() => setSortBy('name')} aria-label="Sắp xếp theo tên nghệ sĩ">Nghệ sĩ {sortBy === 'name' ? '↑' : ''}</button></th><th><button onClick={() => setSortBy('documents')} aria-label="Sắp xếp theo số tài liệu">Tài liệu {sortBy === 'documents' ? '↓' : ''}</button></th></tr></thead><tbody>{[...bundle.top_artists].sort((a, b) => sortBy === 'name' ? a.name.localeCompare(b.name, 'vi') : b.documents - a.documents || a.name.localeCompare(b.name, 'vi')).slice(0, 20).map((artist) => <tr key={artist.id}><td><Link to={`/feed?${filterBase}days=${days}&artist_id=${encodeURIComponent(artist.id)}`}>{artist.name}</Link></td><td>{number(artist.documents)}</td></tr>)}</tbody></table></div></div>}
    <ScopeNote bundle={bundle} />
  </div>
}

export function MagazineHome() {
  const [params, setParams] = useSearchParams()
  const showId = params.get('show_id') || ''
  const [reload, setReload] = useState(0)
  const state = useAsync(() => api.magazineArticles({ days:365, show_id: showId || undefined, limit: 4 }), [showId, reload])
  const setFilter = (key: string, value: string) => { const next = new URLSearchParams(params); if (value) next.set(key, value); else next.delete(key); setParams(next) }
  const bundle = state.data
  return <div className="mag-page mag-home">
    <div className="mag-intro"><div><h1>Nhịp mới của <em>âm nhạc Việt.</em></h1><p>Theo dấu hoạt động của nghệ sĩ sau những sân khấu truyền hình, qua tài liệu và nguồn có thể đối chiếu.</p></div></div>
    {bundle && <><ShowFilter shows={bundle.shows} value={showId} onChange={(value) => setFilter('show_id', value)} />{bundle.roster_status === 'needs_review' && <p className="mag-roster-banner">Danh sách thí sinh trong đồ thị đang chờ kiểm tra. Tin dưới đây được lọc theo các liên kết hiện có.</p>}</>}
    {state.loading && !bundle ? <Loading label="Đang đọc tin nghệ sĩ…" /> : state.error ? <ErrorBox error={state.error} onRetry={() => setReload((n) => n + 1)} /> : bundle && <>
      <section className="mag-lead-section" aria-labelledby="mag-latest"><div className="mag-section-head"><div><h2 id="mag-latest">Tin mới nhất</h2><p>{bundle.items[0] ? `Nguồn xuất bản gần nhất: ${date(bundle.items[0].published_at)}` : 'Chưa có ngày xuất bản trong kỳ'}</p></div><div className="radar-chips news-actions"><Link to={`/feed${showQuery(showId,365)}`}>Đọc tất cả tin <ArrowRight size={17} /></Link><button disabled={state.loading} title="Làm mới" onClick={()=>setReload(reload+1)}><RotateCcw className={state.loading?'animate-spin':''} size={16}/> Làm mới</button></div></div>
        {bundle.items.length ? <div className="mag-lead-grid"><ArticleCard item={bundle.items[0]} lead /><div className="mag-secondary-stories">{bundle.items.slice(1, 4).map((item) => <ArticleCard key={item.document_id} item={item} />)}</div></div> : <div className="mag-empty"><h3>Chưa có tin trong khoảng đang xem</h3><p>Thử chọn chương trình khác.</p></div>}
      </section>
      <Overview showId={showId}/>
      <section className="mag-discover"><h2>Đi sâu vào câu chuyện</h2><div><Link to="/explain">Vì sao liên quan? <ArrowUpRight size={19} /></Link><Link to="/ask">Hỏi đáp <ArrowUpRight size={19} /></Link><Link to="/network">Khám phá mạng âm nhạc <ArrowUpRight size={19} /></Link></div></section>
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
  const sourceInput=params.get('source')||''
  const sourceFilter=useDebounced(sourceInput)
  const [advanced,open]=useState(false)
  const [custom,dates]=useState(params.has('date_from')||params.has('date_to'))
  const [query,filter]=useState('')
  const metric=params.get('metric')||''
  const [reload, setReload] = useState(0)
  const days = [1, 7, 30, 90,365].includes(Number(params.get('days'))) ? Number(params.get('days')) : 30
  const showId = params.get('show_id') || ''
  const artistId = params.get('artist_id') || ''
  const activity = params.get('activity') || ''
  const platform = params.get('platform') || ''
  const dateFrom = params.get('date_from') || ''
  const dateTo = params.get('date_to') || ''
  const rawOffset = Number(params.get('offset'))
  const offset = Number.isSafeInteger(rawOffset) && rawOffset > 0 ? Math.floor(rawOffset / FEED_PAGE_SIZE) * FEED_PAGE_SIZE : 0
  const state = useAsync(() => api.magazineArticles({ days, show_id: showId || undefined, metric, artist_id: artistId || undefined, activity: activity || undefined, platform: platform || undefined, source: sourceFilter || undefined, date_from: dateFrom || undefined, date_to: dateTo || undefined, offset, limit: FEED_PAGE_SIZE }), [days, showId, artistId, metric,activity, platform, sourceFilter, dateFrom, dateTo, offset, reload])
  const people = useAsync(() => api.magazineArtists(showId || undefined), [showId])
  const update = (key: string, value: string) => { const next = new URLSearchParams(params); if (value) next.set(key, value); else next.delete(key); if (key !== 'offset') next.delete('offset'); if(key==='show_id')next.delete('artist_id');if(key==='days'){next.delete('date_from');next.delete('date_to');dates(false)}setParams(next,{replace:key==="source"}) }
  const bundle = state.data
  return <div className="mag-page mag-feed"><div className="mag-page-heading"><h1>Tin & hoạt động</h1><p>Chọn show, nghệ sĩ và nguồn để theo dõi những tài liệu đã có nguồn.</p></div>
    <div className="mag-filter-grid compact-feed">
      <label>Chương trình<select value={showId} onChange={(e) => update('show_id', e.target.value)}><option value="">Tất cả 9 show</option>{bundle?.shows.map((show) => <option value={show.id} key={show.id}>{show.name}</option>)}</select></label>
      <label>Nghệ sĩ<input list="roster-names" value={query||people.data?.find(p=>p.id===artistId)?.name||''} placeholder="Tìm nghệ sĩ" onChange={e=>{
        const v=e.target.value
        const match=people.data?.find(a=>fold(a.name)===fold(v))
        filter(match?'':v)
        if(match||artistId)update('artist_id',match?.id||'')
      }}/><datalist id="roster-names">{people.data?.filter(a=>fold(a.name).includes(fold(query))).map(a=><option key={a.id} value={a.name} label={fold(a.name)}/>)}</datalist></label>
      <label>Thời gian<select value={custom?'range':days} onChange={e=>e.target.value==='range'?dates(true):update('days',e.target.value)}>
        {periods.map(([d,name])=><option key={d} value={d}>{name}</option>)}<option value={90}>90 ngày</option><option value="range">Tùy chọn</option></select></label>
      <button className="more-filters" aria-expanded={advanced} onClick={()=>open(!advanced)}>Bộ lọc nâng cao · {[sourceFilter,platform,activity].filter(Boolean).length} ▾</button>
      {custom&&<><label>Từ ngày<input type="date" value={dateFrom} onChange={(e) => update('date_from', e.target.value)} /></label><label>Đến ngày<input type="date" value={dateTo} onChange={(e) => update('date_to', e.target.value)} /></label>
</>}
      {advanced&&<div className="advanced-feed">
        <label>Loại nguồn<select value={platform} onChange={(e) => update('platform', e.target.value)}><option value="">Mọi loại nguồn</option><option value="web">Báo chí & trang tin</option><option value="youtube">YouTube</option><option value="spotify">Spotify</option></select></label><label>Nguồn chứa tên<input value={sourceInput} onChange={(e) => update('source',e.target.value)} placeholder="Báo hoặc kênh" /></label><label>Loại hoạt động<select value={activity} onChange={(e) => update('activity', e.target.value)}><option value="">Mọi hoạt động</option>{['Tác phẩm','Hợp tác','Biểu diễn','Thí sinh','Giám khảo','Khách mời','Huấn luyện viên','Tranh chấp','Thương hiệu','Hoạt động khác'].map((name) => <option key={name}>{name}</option>)}</select></label>
        <button onClick={()=>open(false)}>Xong</button>
      </div>}
    </div>
    <div className="radar-chips">{Object.entries({show_id:bundle?.shows.find(s=>s.id===showId)?.name,artist_id:people.data?.find(a=>a.id===artistId)?.name,platform,source:sourceInput,activity,metric:({active:'Hoạt động',pairs:'Cặp hợp tác',songs:'Tác phẩm'} as Record<string,string>)[metric]}).map(([k,v])=>v&&<button key={k} onClick={()=>{update(k,'')}}>{v} ×</button>)}
      <button disabled={!params.size&&!query&&!custom} onClick={()=>{filter('');dates(false);setParams({})}}>Xóa tất cả</button>
    </div>
    {state.loading && !bundle ? <Loading label="Đang lấy tin…" /> : state.error ? <ErrorBox error={state.error} onRetry={() => setReload((n) => n + 1)} /> : bundle && <><div className="mag-results-line"><strong>{number(bundle.total)} tài liệu</strong><span>{bundle.period.from} — {bundle.period.to}</span></div>{bundle.items.length ? <div className="mag-feed-list">{bundle.items.map((item) => <ArticleCard key={item.document_id} item={item} />)}</div> : <div className="mag-empty"><h2>Chưa có tin phù hợp</h2><p>Thử mở rộng ngày hoặc bỏ bớt bộ lọc.</p></div>}<FeedPagination
      page={Math.min(Math.floor(offset / FEED_PAGE_SIZE) + 1, Math.ceil(bundle.total / FEED_PAGE_SIZE))}
      total={Math.ceil(bundle.total / FEED_PAGE_SIZE)}
      onPage={(page) => update('offset', page === 1 ? '' : String((page - 1) * FEED_PAGE_SIZE))}
    /><ScopeNote bundle={bundle} /></>}
  </div>
}

export function MagazineTrends(){
  return <Navigate replace to={'/'+location.search+'#am-nhac-qua-so-lieu'}/>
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
  const [q,search]=useState('')
  const [reverse,sort]=useState(false)
  const people=(artists.data??[]).filter(a=>fold(a.name).includes(fold(q))).sort((a,b)=>a.name.localeCompare(b.name,'vi')*(reverse?-1:1))
  return <div className="mag-page mag-artists"><div className="mag-page-heading"><h1>Nghệ sĩ</h1></div>
    {shows.data&&<ShowFilter shows={shows.data} value={showId} onChange={v=>setParams(v?{show_id:v}:{})}/>}
    <div className="radar-chips"><strong>{people.length} nghệ sĩ</strong><input placeholder="Tìm nghệ sĩ" value={q} onChange={e=>search(e.target.value)}/><button onClick={()=>sort(!reverse)}>{reverse?'Z – A':'A – Z'}</button></div>
    {artists.loading?<Loading/>:artists.error?<ErrorBox error={artists.error}/>:<div className="portrait-grid">{people.map(a=><Link key={a.id} to={'/artists/'+a.id}>
      <Cover tile photos={a.photos} id={a.id} name={a.name}/><strong>{a.name} ↗</strong><span>{shows.data?.filter(s=>a.shows.includes(s.id)).map(s=>s.name+(a.verified_shows.includes(s.id)?'':' · Chờ kiểm tra')).join(' · ')}</span>
    </Link>)}</div>}</div>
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
          <Cover key={id} photos={profile.photos} id={id} name={profile.name}>{profile.shows.map(show=><Link key={show.id} to={'/entity/'+show.entity_id}>{show.name} ↗ </Link>)}</Cover>
          <div className="mag-profile-overview">
            <ul>
              {profile.verification_status && <li>Hồ sơ đồ thị · {profile.verification_status}</li>}{profile.shows.map((show) => <li key={show.id}>{show.name} · {profile.verified_shows.includes(show.id) ? 'Đã xác nhận' : 'Chờ kiểm tra'}</li>)}</ul>
            <Link to={`/feed?artist_id=${id}`}>Xem tin tức <ArrowRight size={16}/></Link>
          </div>
          <nav className="mag-profile-tabs" aria-label="Nội dung hồ sơ">
            {Object.entries({ profile: 'Hồ sơ', network:'Mạng quan hệ', articles: 'Bài báo', videos: 'MV & video' }).map(([key, label]) =>
              <Link key={key} to={key==='network'?'/entity/'+id:key === 'profile' ? '?' : `?section=${key}`} aria-current={section === key ? 'page' : undefined}>{label}</Link>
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
