export type Row = Record<string, string | number | boolean | null>

export interface SearchHit {
  id: string
  name: string
  type: string
  degree: number
  pagerank: number | null
}

export interface Neighbor {
  id: string
  name: string
  type: string
  relation: string
  outgoing: boolean
  relation_id: string
  n_documents: number | null
  first_year: number | null
  last_seen: string | null
  weight: number | null
  pagerank: number | null
  community: number | null
}

export type Photo = { url: string; credit: string; license: string; source: string }
const pending = new Map<string,Promise<Photo[]>>()
export function resolveMedia(id:string):Promise<Photo[]> {
  const existing=pending.get(id)
  if(existing)return existing
  const request=fetch('/api/media/'+encodeURIComponent(id),{method:'POST'}).then(async r=>{
    if(!r.ok) throw new Error('Không tải được ảnh')
    return await r.json() as Photo[]
  }).finally(()=>pending.delete(id))
  pending.set(id,request)
  return request
}

export interface EntityDetail {
  photos?: Photo[]
  id: string
  name: string
  type: string
  props: Row
  neighbors: Neighbor[]
  relation_counts: { relation: string; n: number }[]
}

export interface Evidence {
  quote: string
  location: string
  method: string
  confidence: number | null
  title: string
  url: string
  source: string
  platform: string
  published_at: string
}

export interface PathResult {
  found: boolean
  hops?: number
  nodes: { id: string; name: string; type: string }[]
  edges: { relation: string; relation_id: string; source: string; target: string; quote?: string | null; url?: string | null; source_name?: string | null; evidence?: { quote: string; url: string; title: string; source: string; published_at: string }[] }[]
}

export interface FeedItem {
  document_id: string
  title: string
  url: string
  source: string
  published_at: string
  collected_at?: string | null
  platform: string
  relations: { relation: string; relation_id: string; source: string; target: string; evidence: string }[]
}

export interface MagazineShow { id: string; entity_id: string; name: string; year: string; source_status: string; artist_count: number; verified_artist_count: number }
export interface MagazineArtist { photos?: Photo[]; id: string; name: string; shows: string[]; verified_shows: string[] }
export interface MagazineArticle {
  thumbnail_url?: string | null
  content_tag?: string | null
  document_id: string; title: string | null; url: string | null; source: string | null; platform: string | null
  published_at: string | null; collected_at: string | null; summary: string | null; excerpt: string | null
  image_url: string | null; image_credit: string | null; image_source_url: string | null; image_license: string | null
  artists: { id: string; name: string; shows: string[] }[]
  relations: { relation_id: string; relation: string; artist_id: string; artist_name: string; related_name: string; quote: string | null }[]
  activity: string[]
  context?: { name: string; role: string; artist_id: string; relation_id: string | null; related_id: string | null; related_name: string | null }[]
  related_articles?: (MagazineArticle & { reason: string })[]
}
export interface MagazineProfileClaim {
  value: string; source_url: string; verified_at: string | null
  valid_from: string | null; valid_to: string | null; status: string
}
export interface MagazineProfile extends Omit<MagazineArtist, 'shows'> {
  shows: MagazineShow[]; verification_status: string | null; updated_at: string | null
  fields: Record<string, { values: MagazineProfileClaim[]; history: MagazineProfileClaim[]; status: string }>
}
export interface MagazineArchiveItem extends MagazineArticle {
  document_ids: string[]; link_methods: string[]; video_type?: string; roles?: string[]
  release_date?: string | null; video_source_url?: string | null; works?: { id: string; name: string }[]
}
export interface MagazineArchive {
  total: number; items: MagazineArchiveItem[]; next_cursor: string | null
  stats?: { videos: number; official_mvs: number; works: number }
  works?: { id: string; name: string }[]
}
export class ApiError extends Error {
  readonly status: number
  constructor(message: string, status: number) { super(message); this.status = status }
}
export interface MagazineBundle {
  shows: MagazineShow[]; items: MagazineArticle[]; total: number; period: { from: string; to: string; days: number }
  daily: { date: string; documents: number }[]; platforms?: { platform: string; documents: number }[]
  top_artists: { id: string; name: string; documents: number }[]
  activity: { name: string; documents: number }[]; roster_status: 'confirmed' | 'needs_review'
}

export interface AlertItem {
  entity_id: string
  name: string
  kind: string
  scope_steps?: number
  count_7d: number
  baseline_daily_mean: number
  z_score: number | null
  anomaly: boolean
  requires_more_history: boolean
  sources?: { evidence_id: string; title: string; url: string; source: string; published_at?: string; relation: string; related_name: string; distance?: number; path?: string[]; quote?: string }[]
}

export interface TrendBundle {
  days: number
  daily: { date: string; documents: number }[]
  top_entities: { id: string; name: string; documents: number }[]
  total_documents: number
  comparison?: { current: number; previous: number; delta: number; change_percent: number | null; comparison: string }
  previous_daily?: { date: string; documents: number }[]
  coverage?: { status: string; current_days: number; previous_days: number }
  period?: { from: string; previous_from: string; to: string }
  top_communities?: { id: string; name: string; size: number; documents: number }[]
  topics?: { topic: string; documents: number }[]
  sentiment?: { sentiment: string; documents: number }[]
  classification_status?: { status?: string; model_version?: string | null }
}

export interface OverviewBundle {
  period: { days: number; from: string; to: string; previous_from: string; previous_to: string }
  generated_at: string
  latest_collected_at: string | null
  latest_published_at: string | null
  coverage: { status: string; note: string }
  metrics: Record<string, { current: number; previous: number; delta: number; change_percent: number | null; comparison: string }>
  daily: { date: string; documents: number }[]
  top_entities: { id: string; name: string; documents: number; previous_documents: number; delta: number }[]
  top_communities: { id: string; name: string; size: number; documents: number }[]
  analysis_snapshot: { graph_version: string | null; generated_at: string | null } | null
  recent_documents: FeedItem[]
  platforms: { platform: string; documents: number }[]
  topics: { status: string; items: { topic: string; documents: number }[] }
  sentiment: { status: string; interpretation: string; items: { sentiment: string; documents: number }[] }
  new_relations: { event_id: string; reviewed_at: string; relation: string; source: string; target: string; published_at: string; quote: string; url: string; title: string; source_name: string }[]
  source_document_limit: number | null
}

export interface ClassificationBundle {
  status: { status?: string; model_version?: string | null; classified?: number; failed?: number; remaining?: number }
  items: { document_id: string; title?: string; url?: string; source?: string; published_at?: string; classified_at?: string; model_version: string; status: string; topics: string[]; sentiment?: string; quote?: string; error?: string }[]
  offset: number
  limit: number
}

export interface UpdateStatus {
  timezone: string
  schedule: Record<string, string>
  checkpoints: Record<string, Record<string, unknown> | null>
  sources?: Record<string, { status: string; updated_at?: string; detail?: string }>
  reports: Record<string, Record<string, unknown> | null>
  pipeline?: { status?: string; updated_at?: string; steps?: Record<string, { status?: string; ready?: number; pending_review?: number; rejected?: number; error?: string }> } | null
  scheduler: { status: string; heartbeat_at?: string; next_runs?: Record<string, string | null>; age_seconds?: number }
  sentiment: string
  topics: string
  content_classification?: { status?: string; model_version?: string | null; classified?: number; failed?: number; remaining?: number; pending?: number }
  checked_at: string
}

export interface AnalysisSnapshot {
  graph_version: string
  analysis_run_id: string
  generated_at: string
  graph_nodes: number
  graph_relations: number
  periods?: number[][]
}

export interface AskTurn {
  artist_ids: string[]
  work_id?: string | null
  operation?: string | null
  date_from?: string | null
  date_to?: string | null
}

export interface AnswerResult {
  claims?: { text: string; source_ids: string[] }[]
  conversation_context?: AskTurn[]
  pagination?: { page: number; total: number; has_more: boolean }
  calculation?: { unit: string; counts: number[]; roles: string[] }
  time_scope?: { from?: string | null; to?: string | null; basis?: string | null }
  clarification_questions?: string[]
  status: string
  answer: string
  source_ids: string[]
  sources?: { source_id: string; evidence_type?: 'graph' | 'press' | 'mention' | 'snapshot'; graph_path?: { source: string; target: string }[]; text: string; url: string; title: string; published_at?: string | null }[]
  retrieval?: Record<string, unknown>
}

export interface AskSuggestions {
  mode: 'latest' | 'follow_up'
  status: string
  questions: string[]
}

export type NetworkBundle = Record<string, Row[]>

const sourceTextFields = new Set(['title', 'summary', 'quote', 'text'])

async function readSourceJson<T>(response: Response): Promise<T> {
  const decoder = document.createElement('textarea')
  return JSON.parse(await response.text(), (key, value: unknown) => {
    if (!sourceTextFields.has(key) || typeof value !== 'string') return value

    // Decode only entity tokens. The resulting strings are rendered as React text.
    let decoded = value
    for (let pass = 0; pass < 3; pass++) {
      const next = decoded.replace(/&(?:#(?:[0-9]{1,8}|x[0-9a-f]{1,8})|[a-z][a-z0-9]{1,31});/gi, (entity) => {
        decoder.innerHTML = entity
        return decoder.value
      })
      if (next === decoded) break
      decoded = next
    }
    return decoded
  }) as T
}

async function get<T>(path: string, params: Record<string, string | number | string[] | undefined> = {}): Promise<T> {
  const qs = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value === undefined || value === '') return
    if (Array.isArray(value)) value.forEach((item) => qs.append(key, item))
    else qs.set(key, String(value))
  })
  const res = await fetch(`/api${path}${qs.size ? `?${qs}` : ''}`)
  if (!res.ok) throw new ApiError((await res.json().catch(() => null))?.detail ?? res.statusText, res.status)
  return readSourceJson<T>(res)
}

export const api = {
  map: (full:boolean)=>get<{nodes:(import('./components/EgoGraph').Vertex & {shows:string[]})[];edges:import('./components/EgoGraph').Line[];shows:MagazineShow[];generated_at:string}>('/network/graph',{full:Number(full)}),
  leaders: ()=>get<{period:string;nodes:number;edges:number;leaders:{id:string;name:string;score:number}[]}[]>('/network/periods'),
  magazineOverview: (params:Record<string,string|number>)=>get<MagazineBundle & {metrics:Record<string,number>;previous:Record<string,number>;ranking:MagazineBundle['top_artists'];previous_period:MagazineBundle['period']}>('/magazine/overview',params),
  magazineProfile: (id: string) => get<MagazineProfile>(`/magazine/artists/${encodeURIComponent(id)}`),
  magazineArchive: (id: string, section: 'articles' | 'videos', filters: Record<string, string | undefined>) =>
    get<MagazineArchive>(`/magazine/artists/${encodeURIComponent(id)}/${section}`, filters),
  magazineShows: () => get<MagazineShow[]>('/magazine/shows'),
  magazineArtists: (show_id?: string) => get<MagazineArtist[]>('/magazine/artists', { show_id }),
  magazineArticles: (params: { metric?: string; days?: number; show_id?: string; artist_id?: string; source?: string; activity?: string; date_from?: string; date_to?: string; platform?: string; limit?: number; offset?: number } = {}) => get<MagazineBundle>('/magazine/articles', params),
  magazineThumbnail: async (documentId: string): Promise<{ thumbnail_url: string | null }> => {
    const response = await fetch(`/api/magazine/articles/${encodeURIComponent(documentId)}/thumbnail`, { method: 'POST' })
    if (!response.ok) throw new Error(response.statusText)
    return response.json()
  },
  magazineArticle: (documentId: string, artist_id?: string) => get<MagazineArticle>(`/magazine/articles/${encodeURIComponent(documentId)}`, { artist_id }),
  network: (graph_version?: string) => get<NetworkBundle>('/network', { graph_version }),
  snapshots: () => get<AnalysisSnapshot[]>('/analysis/snapshots'),
  rankings: (measure: string, role?: string, limit = 30, graph_version?: string) => get<Row[]>('/rankings', { measure, role, limit, graph_version }),
  communities: (graph_version?: string) => get<Row[]>('/communities', { graph_version }),
  search: (q: string) => get<SearchHit[]>('/search', { q }),
  entity: (id: string, limit = 60, complete = false) => get<EntityDetail>(`/entity/${encodeURIComponent(id)}`, { limit, complete: complete ? 1 : undefined }),
  evidence: (relationId: string) => get<Evidence[]>(`/evidence/${encodeURIComponent(relationId)}`),
  path: (source: string, target: string, maxHops = 3) => get<PathResult>('/path', { source, target, max_hops: maxHops }),
  feed: (params: { entity_id?: string; source?: string; platform?: string; date_from?: string; date_to?: string; limit?: number; offset?: number }) => get<FeedItem[]>('/feed', params),
  alerts: (scopeSteps = 1, eventTypes?: string[]) => get<AlertItem[]>('/alerts', { scope_steps: scopeSteps, event_types: eventTypes }),
  trends: (days = 30, entity_id?: string, source?: string, community_id?: string, topic?: string, sentiment?: string) => get<TrendBundle>('/trends', { days, entity_id, source, community_id, topic, sentiment }),
  overview: (days = 7, source?: string) => get<OverviewBundle>('/overview', { days, source }),
  classifications: (limit = 10, offset = 0) => get<ClassificationBundle>('/classifications', { limit, offset }),
  updateStatus: () => get<UpdateStatus>('/update-status'),
  explain: (body: { source: string; target: string; max_hops?: number; relation_types?: string[]; date_from?: string; date_to?: string }) =>
    fetch('/api/explain', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(async (res) => {
      if (!res.ok) throw new ApiError((await res.json().catch(() => null))?.detail ?? res.statusText, res.status)
      return readSourceJson<PathResult>(res)
    }),
  ask: (body: { question: string; page?: number; conversation_context?: AskTurn[]; context_artist_ids?: string[]; method: 'graph' | 'vector'; max_hops?: number; relation_types?: string[]; date_from?: string; date_to?: string }) =>
    fetch('/api/ask', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: AbortSignal.timeout(50_000) }).then(async (res) => {
      if (!res.ok) {
        const detail: unknown = (await res.json().catch(() => null))?.detail
        throw new Error(typeof detail === 'string' && detail ? detail : 'Máy chủ chưa xử lý được câu hỏi. Bạn có thể thử lại.')
      }
      return readSourceJson<AnswerResult>(res)
    }),
  askSuggestions: (body: { question?: string; answer?: string; entity_ids?: string[]; date_from?: string; date_to?: string; relation_types?: string[] } = {}) =>
    fetch('/api/ask/suggestions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: AbortSignal.timeout(45_000) }).then(async (res) => {
      if (!res.ok) throw new ApiError((await res.json().catch(() => null))?.detail ?? res.statusText, res.status)
      return (await res.json()) as AskSuggestions
    }),
}
