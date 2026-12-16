import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { ExternalLink, LoaderCircle } from 'lucide-react'
import { api, type AnswerResult, type AskSuggestions } from '../api'
import { Card, ErrorBox, PageHeader } from '../components/ui'
import { RELATION_LABEL } from '../labels'

// Thực thể của câu vừa hỏi (seed + các nút trên đường đi) để máy chủ lấy quan hệ xung quanh làm ngữ cảnh gợi ý.
function entityIds(result: AnswerResult): string[] {
  const retrieval = (result.retrieval ?? {}) as { seeds?: { id?: unknown }[]; items?: { nodes?: { id?: unknown }[] }[] }
  const ids = [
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
  const [suggesting, setSuggesting] = useState(false)
  const suggestRequest = useRef(0)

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

  useEffect(() => { void loadSuggestions() }, [])

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (loading || question.trim().length < 4) return
    const asked = question.trim()
    setLoading(true)
    setResult(null)
    ++suggestRequest.current
    setSuggestions(null)
    setSuggesting(false)
    setError(undefined)
    try {
      const answer = await api.ask({
        question: asked,
        method: 'graph',
        relation_types: relationTypes.length ? relationTypes : undefined,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
      })
      setResult(answer)
      if (!answer.status.startsWith('ambiguous_')) {
        void loadSuggestions({ question: asked, answer: answer.answer, entity_ids: entityIds(answer) })
      }
    } catch (err) {
      setError(err instanceof DOMException && err.name === 'TimeoutError'
        ? new Error('Câu hỏi mất quá nhiều thời gian. Bạn có thể bấm tìm lại.')
        : err)
    } finally {
      setLoading(false)
    }
  }
  const followUp = suggestions?.mode === 'follow_up'
  return (
    <div className="space-y-6">
      <PageHeader title="Hỏi đáp có nguồn" subtitle="Hỏi về nghệ sĩ, bài hát, công ty; câu trả lời đi theo quan hệ trong đồ thị và kèm bằng chứng." />
      <form onSubmit={submit}>
        <Card>
          <textarea aria-label="Câu hỏi" value={question} onChange={(e) => setQuestion(e.target.value)} rows={3} maxLength={1200} placeholder="Đặt câu hỏi về nghệ sĩ, tác phẩm, công ty hoặc tin mới…" className="w-full resize-y rounded-lg border border-slate-300 p-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-700 focus:outline-none" />
          <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-end gap-2"><label className="text-xs text-slate-500">Từ<input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} className="ml-1 h-9 rounded-lg border border-slate-300 px-2 text-sm text-slate-800" /></label><label className="text-xs text-slate-500">Đến<input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} className="ml-1 h-9 rounded-lg border border-slate-300 px-2 text-sm text-slate-800" /></label></div>
            <button type="submit" disabled={loading || question.trim().length < 4} aria-busy={loading} className="ask-submit inline-flex min-h-10 w-full items-center justify-center gap-2 rounded-lg px-4 py-2 sm:w-auto">
              {loading && <LoaderCircle aria-hidden="true" className="h-4 w-4 motion-safe:animate-spin" />}
              {loading ? 'Đang tìm bằng chứng…' : 'Tìm bằng chứng'}
            </button>
          </div>
          <div role="status" aria-atomic="true">
            {loading && <p className="mt-3 text-sm text-slate-700">Đang tìm bằng chứng từ các nguồn đã lưu. Quá trình này có thể mất vài giây.</p>}
          </div>
          {error ? <div className="mt-3"><ErrorBox error={error} /></div> : null}
          {(suggesting || suggestions?.questions.length) ? <div className="mt-4" aria-live="polite">
            <p className="text-xs font-medium text-slate-500">{followUp ? 'Hỏi tiếp' : 'Gợi ý từ tin mới nhất'}</p>
            {suggesting ? <p className="mt-1 inline-flex items-center gap-1 text-xs text-slate-500"><LoaderCircle aria-hidden="true" className="h-3 w-3 motion-safe:animate-spin" />Đang gợi ý câu hỏi…</p>
              : <div className="mt-1 flex flex-wrap gap-x-4 gap-y-1">{suggestions?.questions.map((item) => <button key={item} type="button" onClick={() => setQuestion(item)} className="ask-example min-h-8 text-left underline underline-offset-2">{item}</button>)}</div>}
          </div> : null}
        </Card>
      </form>
      <details className="rounded-lg border border-slate-200 bg-white px-4 py-3">
        <summary className="cursor-pointer text-sm font-medium text-slate-700">Lọc loại quan hệ {relationTypes.length ? `(${relationTypes.length})` : '(tất cả)'}</summary>
        <div className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">{Object.entries(RELATION_LABEL).map(([key, label]) => <label key={key} className="flex items-center gap-2 text-xs text-slate-600"><input type="checkbox" checked={!relationTypes.length || relationTypes.includes(key)} onChange={(e) => setRelationTypes((current) => {
          const selected = current.length ? current : Object.keys(RELATION_LABEL)
          const next = e.target.checked ? [...selected, key] : selected.filter((type) => type !== key)
          return next.length === Object.keys(RELATION_LABEL).length ? [] : next
        })} />{label}</label>)}</div>
      </details>
      {result?.answer && <div role="status">
        <Card title={result.status.startsWith('ambiguous_') ? 'Cần làm rõ câu hỏi' : 'Câu trả lời'}>
          <p className="whitespace-pre-wrap break-words text-sm text-slate-700">{result.answer}</p>
          {!!result.clarification_questions?.length && <ul className="mt-3 space-y-1">
            {result.clarification_questions.map((item) => <li key={item}>
              <button type="button" onClick={() => setQuestion(item)} className="ask-example min-h-8 text-left underline underline-offset-2">{item}</button>
            </li>)}
          </ul>}
        </Card>
      </div>}
      {!!result?.sources?.length && <Card title="Bằng chứng" subtitle="Truy xuất bằng GraphRAG">
        <ul className="space-y-3">{result.sources?.map((source) => <li key={source.source_id} className="text-sm">
            <p className="text-slate-700">“{source.text}”</p>
            {source.url ? <a href={source.url} target="_blank" rel="noreferrer" className="mt-1 inline-flex items-center gap-1 text-xs text-blue-800 hover:underline">{source.title || source.source_id}<ExternalLink aria-hidden="true" className="h-3 w-3 shrink-0" /></a>
              : <span className="mt-1 text-xs text-slate-600">{source.title || source.source_id}</span>}
            {source.published_at && <time className="ml-2 text-xs text-slate-600" dateTime={source.published_at.slice(0, 10)}>{source.published_at.slice(0, 10).split('-').reverse().join('/')}</time>}
          </li>)}</ul>
      </Card>}
    </div>
  )
}
