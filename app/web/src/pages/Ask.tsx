import { useState } from 'react'
import type { FormEvent } from 'react'
import { ExternalLink, GitBranch, LoaderCircle, Search } from 'lucide-react'
import { api, type AnswerResult } from '../api'
import { Card, Chip, ErrorBox, PageHeader } from '../components/ui'
import { RELATION_LABEL } from '../labels'

const EXAMPLES = ['Ai từng hợp tác với Hoàng Dũng và gần đây có tin mới?', 'Công ty nào phát hành bài của nghệ sĩ thuộc cộng đồng này?']
type Method = 'graph' | 'vector'

export function AskPage() {
  const [question, setQuestion] = useState('')
  const [method, setMethod] = useState<Method>('graph')
  const [maxHops, setMaxHops] = useState(3)
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [relationTypes, setRelationTypes] = useState<string[]>([])
  const [submission, setSubmission] = useState<{ result: AnswerResult; method: Method } | null>(null)
  const [error, setError] = useState<unknown>()
  const [loading, setLoading] = useState(false)
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (loading || question.trim().length < 4) return
    setLoading(true)
    setSubmission(null)
    setError(undefined)
    try {
      const result = await api.ask({
        question: question.trim(),
        method,
        max_hops: maxHops,
        relation_types: method === 'graph' && relationTypes.length ? relationTypes : undefined,
        date_from: dateFrom || undefined,
        date_to: dateTo || undefined,
      })
      setSubmission({ result, method })
    } catch (err) {
      setError(err instanceof DOMException && err.name === 'TimeoutError'
        ? new Error('Câu hỏi mất quá nhiều thời gian. Bạn có thể bấm tìm lại.')
        : err)
    } finally {
      setLoading(false)
    }
  }
  const result = submission?.result
  return (
    <div className="space-y-6">
      <PageHeader title="Hỏi đáp có nguồn" subtitle="So sánh truy xuất GraphRAG tối đa 3 bước với tìm kiếm vector trên cùng kho bằng chứng." />
      <form onSubmit={submit}>
        <Card>
          <textarea aria-label="Câu hỏi" value={question} onChange={(e) => setQuestion(e.target.value)} rows={3} maxLength={1200} placeholder="Đặt câu hỏi về nghệ sĩ, tác phẩm, công ty hoặc tin mới…" className="w-full resize-y rounded-lg border border-slate-300 p-3 text-sm text-slate-900 placeholder:text-slate-400 focus:border-blue-700 focus:outline-none" />
          <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
            <div className="flex flex-wrap items-end gap-2"><div role="group" aria-label="Phương thức truy xuất" className="ask-methods flex items-center gap-2"><Chip active={method === 'graph'} onClick={() => setMethod('graph')}><span className="inline-flex items-center gap-1"><GitBranch className="h-3.5 w-3.5" />GraphRAG</span></Chip><Chip active={method === 'vector'} onClick={() => setMethod('vector')}><span className="inline-flex items-center gap-1"><Search className="h-3.5 w-3.5" />Vector</span></Chip></div><label className="text-xs text-slate-500">Bước<select value={maxHops} onChange={(e) => setMaxHops(Number(e.target.value))} className="ml-1 h-9 rounded-lg border border-slate-300 bg-white px-2 text-sm text-slate-800">{[1, 2, 3].map((h) => <option key={h} value={h}>{h}</option>)}</select></label><label className="text-xs text-slate-500">Từ<input type="date" value={dateFrom} onChange={(e) => setDateFrom(e.target.value)} className="ml-1 h-9 rounded-lg border border-slate-300 px-2 text-sm text-slate-800" /></label><label className="text-xs text-slate-500">Đến<input type="date" value={dateTo} onChange={(e) => setDateTo(e.target.value)} className="ml-1 h-9 rounded-lg border border-slate-300 px-2 text-sm text-slate-800" /></label></div>
            <button type="submit" disabled={loading || question.trim().length < 4} aria-busy={loading} className="ask-submit inline-flex min-h-10 w-full items-center justify-center gap-2 rounded-lg px-4 py-2 sm:w-auto">
              {loading && <LoaderCircle aria-hidden="true" className="h-4 w-4 motion-safe:animate-spin" />}
              {loading ? 'Đang tìm câu trả lời…' : 'Tìm bằng chứng'}
            </button>
          </div>
          <div role="status" aria-atomic="true">
            {loading && <p className="mt-3 text-sm text-slate-700">Đang tìm bằng chứng từ các nguồn đã lưu. Quá trình này có thể mất vài giây.</p>}
          </div>
          {error ? <div className="mt-3"><ErrorBox error={error} /></div> : null}
          <div className="mt-4 flex flex-wrap gap-x-4 gap-y-1">{EXAMPLES.map((example) => <button key={example} type="button" onClick={() => setQuestion(example)} className="ask-example min-h-8 text-left underline underline-offset-2">{example}</button>)}</div>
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
      {result && <Card title={result.status === 'ok' ? 'Trả lời' : result.sources?.length ? 'Bằng chứng tìm được' : 'Chưa đủ cơ sở'} subtitle={submission?.method === 'graph' ? 'Truy xuất bằng GraphRAG' : 'Truy xuất bằng Vector'}>
        <p className="whitespace-pre-wrap text-sm leading-6 text-slate-800">{result.answer}</p>
        {result.sources?.length ? <div className="mt-5 border-t border-slate-200 pt-4">
          <h3 className="text-xs font-medium text-slate-500">{result.status === 'ok' ? 'Nguồn được trích' : 'Nguồn để đối chiếu'}</h3>
          <ul className="mt-2 space-y-3">{result.sources.map((source) => <li key={source.source_id} className="text-sm">
            <p className="text-slate-700">“{source.text}”</p>
            {source.url ? <a href={source.url} target="_blank" rel="noreferrer" className="mt-1 inline-flex items-center gap-1 text-xs text-blue-800 hover:underline">{source.title || source.source_id}<ExternalLink aria-hidden="true" className="h-3 w-3 shrink-0" /></a>
              : <span className="mt-1 text-xs text-slate-600">{source.title || source.source_id}</span>}
            {source.published_at && <time className="ml-2 text-xs text-slate-600" dateTime={source.published_at.slice(0, 10)}>{source.published_at.slice(0, 10).split('-').reverse().join('/')}</time>}
          </li>)}</ul>
        </div> : null}
      </Card>}
    </div>
  )
}
