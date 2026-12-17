import { useEffect, useRef, useState } from 'react'
import { ExternalLink, LoaderCircle, Search } from 'lucide-react'
import { api, type AnswerResult, type AskSuggestions } from '../api'
import { Card, ErrorBox, PageHeader } from '../components/ui'
import { RELATION_LABEL } from '../labels'
import './Ask.css'

// Thực thể của câu vừa hỏi (seed + các nút trên đường đi) để máy chủ lấy quan hệ xung quanh làm ngữ cảnh gợi ý.
function entityIds(result: AnswerResult): string[] {
  const retrieval = (result.retrieval ?? {}) as { seeds?: { id?: unknown }[]; items?: { nodes?: { id?: unknown }[] }[] }
  const ids = [
    ...(result.sources ?? []).flatMap((source) => (source.graph_path ?? []).flatMap((edge) => [edge.source, edge.target])),
    ...(retrieval.seeds ?? []).map((seed) => seed.id),
    ...(retrieval.items ?? []).slice(0, 3).flatMap((item) => (item.nodes ?? []).map((node) => node.id)),
  ]
  return [...new Set(ids.filter((id): id is string => typeof id === 'string' && id.length > 0))].slice(0, 6)
}

export function AskPage() {
  const [question, setQuestion] = useState('')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [relationTypes, setRelationTypes] = useState<string[]>([])
  const [result, setResult] = useState<AnswerResult | null>(null)
  const [error, setError] = useState<unknown>()
  const [loading, setLoading] = useState(false)
  const [suggestions, setSuggestions] = useState<AskSuggestions | null>(null)
  const [suggesting, setSuggesting] = useState(true)
  const suggestRequest = useRef(0)
  const history = useRef<AnswerResult['conversation_context']>([])
  const requestHistory = useRef<AnswerResult['conversation_context']>([])

  // Chỉ lấy kết quả của lần gọi gần nhất; gợi ý lỗi thì ẩn đi, không thay bằng câu viết sẵn.
  const loadSuggestions = async (body: Parameters<typeof api.askSuggestions>[0] = {}) => {
    const id = ++suggestRequest.current
    setSuggesting(true)
    setSuggestions(null)
    try {
      const next = await api.askSuggestions(body)
      if (id === suggestRequest.current) setSuggestions(next)
    } catch {
      if (id === suggestRequest.current) setSuggestions(null)
    } finally {
      if (id === suggestRequest.current) setSuggesting(false)
    }
  }

  useEffect(() => {
    let active = true
    void Promise.resolve().then(() => {
      if (active && !suggestRequest.current) void loadSuggestions()
    })
    return () => { active = false }
  }, [])

  function clearResult() {
    setResult(null)
    setError(undefined)
    ++suggestRequest.current
    setSuggestions(null)
    setSuggesting(false)
  }

  const submit = async (text: string, page = 1, paging = false) => {
    const asked = text.trim()
    if (loading || asked.length < 4) return
    setQuestion(asked)
    clearResult()
    setLoading(true)
    try {
      const filters = {
        relation_types: relationTypes.length ? relationTypes : undefined,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
      }
      if (!paging) requestHistory.current = history.current
      const answer = await api.ask({ question: asked, method: 'graph', page, conversation_context: requestHistory.current, ...filters })
      if (answer.conversation_context) history.current = answer.conversation_context
      setResult(answer)
      if (answer.status === 'ok' && entityIds(answer).length) {
        void loadSuggestions({ question: asked, entity_ids: entityIds(answer), ...filters })
      }
    } catch (err) {
      setError(err instanceof DOMException && err.name === 'TimeoutError'
        ? new Error('Câu hỏi mất quá nhiều thời gian. Bạn có thể bấm tìm lại.')
        : err)
    } finally {
      setLoading(false)
    }
  }
  const cited = (result?.sources ?? []).filter(s => result?.source_ids?.includes(s.source_id))
  const sourceKey = (s: typeof cited[number]) => JSON.stringify([s.evidence_type, s.url, s.text])
  const sources = [...new Map(cited.map(s => [sourceKey(s), s])).values()]
  const references = (ids: string[]) => [...new Set(cited.filter(s => ids.includes(s.source_id))
    .map(s => sources.findIndex(t => sourceKey(s) === sourceKey(t)) + 1))]
  const page = result?.pagination
  const claims = result?.claims ?? []
  const header = claims.length && result?.answer.endsWith(claims.map(c => c.text).join('\n'))
    ? result.answer.slice(0, -claims.map(c => c.text).join('\n').length).trim() : result?.answer
  const followUp = suggestions?.mode === 'follow_up'
  return (
    <div className="space-y-6">
      <PageHeader title="Hỏi đáp có nguồn" subtitle="Hỏi về nghệ sĩ, bài hát, công ty; câu trả lời đi theo quan hệ trong đồ thị và kèm bằng chứng." />
      <button type="button" className="ask-example min-h-9 text-sm underline" disabled={loading} onClick={() => {
        clearResult()
        history.current = []
        requestHistory.current = []
        setQuestion('')
        setDateFrom('')
        setDateTo('')
        setRelationTypes([])
        void loadSuggestions()
      }}>Bắt đầu lượt hỏi mới</button>
      <form onSubmit={(event) => { event.preventDefault(); void submit(question) }}>
        <Card>
          <textarea aria-label="Câu hỏi" disabled={loading} value={question} onChange={(e) => { clearResult(); setQuestion(e.target.value) }} rows={3} maxLength={1200} placeholder="Đặt câu hỏi về nghệ sĩ, tác phẩm, công ty hoặc tin mới…" className="w-full resize-y rounded-lg border border-slate-300 p-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-700 focus:outline-none" />
          <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-end gap-2"><label className="text-xs text-slate-500">Ngày đăng từ<input type="date" value={dateFrom} disabled={loading} onChange={(e) => { clearResult(); setDateFrom(e.target.value) }} className="ml-1 h-9 rounded-lg border border-slate-300 px-2 text-sm text-slate-800" /></label><label className="text-xs text-slate-500">Đến<input type="date" value={dateTo} disabled={loading} onChange={(e) => { clearResult(); setDateTo(e.target.value) }} className="ml-1 h-9 rounded-lg border border-slate-300 px-2 text-sm text-slate-800" /></label></div>
            <button type="submit" disabled={loading || question.trim().length < 4} aria-busy={loading} className="ask-submit inline-flex min-h-11 w-full items-center justify-center gap-2 rounded-lg px-5 py-2 sm:w-auto">
              {loading
                ? <LoaderCircle aria-hidden="true" className="h-4 w-4 motion-safe:animate-spin" />
                : <Search aria-hidden="true" className="h-4 w-4" />}
              {loading ? 'Đang tìm kiếm…' : 'Tìm kiếm'}
            </button>
          </div>
          <div role="status" aria-atomic="true">
            {loading && <p className="mt-3 text-sm text-slate-700">Đang tìm bằng chứng từ các nguồn đã lưu. Quá trình này có thể mất vài giây.</p>}
          </div>
          {error ? <div className="mt-3"><ErrorBox error={error} /></div> : null}
          {(suggesting || suggestions?.questions.length) ? <div className="mt-4" aria-live="polite">
            <p className="text-xs font-medium text-slate-500">{followUp ? 'Hỏi tiếp' : 'Gợi ý từ tin mới nhất'}</p>
            {suggesting ? <p className="mt-1 inline-flex items-center gap-1 text-xs text-slate-500"><LoaderCircle aria-hidden="true" className="h-3 w-3 motion-safe:animate-spin" />Đang gợi ý câu hỏi…</p>
              : <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1">{suggestions?.questions.map((item) => <button key={item} type="button" disabled={loading} onClick={() => void submit(item)} className="ask-example min-h-8 text-left underline underline-offset-2">{item}</button>)}</div>}
          </div> : null}
        </Card>
      </form>
      <details className="rounded-lg border border-slate-200 bg-white px-4 py-3">
        <summary className="cursor-pointer text-sm font-medium text-slate-700">Lọc loại quan hệ {relationTypes.length ? `(${relationTypes.length})` : '(tự động theo câu hỏi)'}</summary>
        <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">{Object.entries(RELATION_LABEL).map(([key, label]) => <label key={key} className="flex items-center gap-2 text-xs text-slate-600"><input type="checkbox" disabled={loading} checked={relationTypes.includes(key)} onChange={(e) => {
          clearResult()
          setRelationTypes(e.target.checked ? [...relationTypes, key] : relationTypes.filter((type) => type !== key))
        }} />{label}</label>)}</div>
      </details>
      {result?.answer && <div role="status">
        <Card title={result.status.startsWith('ambiguous_') ? 'Cần làm rõ câu hỏi' : result.status === 'partial' ? 'Đã xác nhận một phần' : 'Câu trả lời'}>
          {header && <p className="mb-2 whitespace-pre-wrap break-words text-sm text-slate-700">{header}</p>}
          {claims.map((claim, index) => <p key={index} className="mb-1 whitespace-pre-wrap break-words text-sm text-slate-700">
            {claim.text} {references(claim.source_ids).map(n => <a className="mr-1 underline" key={n} href={'#proof-' + n} aria-label={'Nguồn ' + n}>[{n}]</a>)}
          </p>)}
          {page && (page.has_more || page.page > 1) && <nav aria-label="Trang kết quả" className="mt-3 flex items-center gap-4 text-sm">
            <button type="button" className="min-h-10 underline disabled:opacity-40" disabled={loading || page.page === 1} onClick={() => void submit(question, page.page - 1, true)}>Trang trước</button>
            <span>Trang {page.page}/{Math.ceil(page.total / 10)}</span>
            <button type="button" className="min-h-10 underline disabled:opacity-40" disabled={loading || !page.has_more} onClick={() => void submit(question, page.page + 1, true)}>Trang sau</button>
          </nav>}
          {!!result.clarification_questions?.length && <ul className="mt-3 space-y-1">
            {result.clarification_questions.map((item) => <li key={item}>
              <button type="button" disabled={loading} onClick={() => void submit(item)} className="ask-example min-h-8 text-left underline underline-offset-2">{item}</button>
            </li>)}
          </ul>}
        </Card>
      </div>}
      {!!sources.length && <Card title={sources[0].evidence_type === 'press' ? 'Thông tin từ báo chí'
        : sources[0].evidence_type === 'mention' ? 'Tài liệu nhắc tên' : sources[0].evidence_type === 'snapshot' ? 'Dữ liệu phân tích' : 'Bằng chứng trực tiếp'}
        subtitle="Nguồn được trích trong câu trả lời">
        <ul className="space-y-3">{sources.map((source, index) => <li id={'proof-' + (index+1)} key={source.source_id} className="scroll-mt-24 break-words text-sm">
            <strong>[{index + 1}]</strong>
            <p className="text-slate-700">“{source.text}”</p>
            {source.url ? <a href={source.url} target="_blank" rel="noreferrer" className="mt-1 inline-flex items-center gap-1 text-xs text-blue-800 hover:underline">{source.title || source.source_id}<ExternalLink aria-hidden="true" className="h-3 w-3 shrink-0" /></a>
              : <span className="mt-1 text-xs text-slate-600">{source.title || source.source_id}</span>}
            {source.published_at && <time className="ml-2 text-xs text-slate-600" dateTime={source.published_at.slice(0, 10)}>{source.published_at.slice(0, 10).split('-').reverse().join('/')}</time>}
          </li>)}</ul>
      </Card>}
    </div>
  )
}
