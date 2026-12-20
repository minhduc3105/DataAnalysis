import { useEffect, useState, type ReactNode } from 'react'
import { resolveMedia, type Photo } from '../api'
import { TYPE_LABEL } from '../labels'

export function Cover({
  id,
  name,
  type = 'Person',
  tile = false,
  photos,
  children,
}: {
  id: string
  name: string
  type?: string
  tile?: boolean
  photos?: Photo[]
  children?: ReactNode
}) {
  const [hover, setHover] = useState(false)
  const [broken, setBroken] = useState<string[]>([])
  const [loaded, setLoaded] = useState<Photo[] | null>(null)
  const [failed, setFailed] = useState(false)
  const [retry, setRetry] = useState(0)
  const needsLookup = !tile && !photos?.length
  useEffect(() => {
    if (!needsLookup) return
    let alive = true
    resolveMedia(id).then(
      (data) => {
        if (alive) setLoaded(data)
      },
      () => {
        if (alive) setFailed(true)
      },
    )
    return () => {
      alive = false
    }
  }, [id, needsLookup, retry])
  const pictures = (photos?.length ? photos : loaded ?? []).filter((p) => !broken.includes(p.url)).slice(0, 2)
  const initials = name
    .split(/\s+/)
    .slice(0, 2)
    .map((w) => w[0])
    .join('')
  const portrait = !tile && (type === 'Person' || type === 'Group') && pictures[0]
  const hue = [...id].reduce((a, b) => a * 31 + b.charCodeAt(0), 0) % 360
  return (
    <div
      onPointerEnter={() => {
        if (tile) setHover(true)
      }}
      onFocusCapture={() => {
        if (tile) setHover(true)
      }}
      className={tile ? 'artist-picture' : portrait ? 'entity-cover artist-cover' : 'entity-cover'}
      style={{ background: 'linear-gradient(135deg,hsl(' + hue + ',45%,23%),hsl(' + (hue + 38) + ',49%,54%))' }}
    >
      {portrait ? (
        <span aria-hidden="true" className="cover-backdrop" style={{ backgroundImage: `url("${portrait.url}")` }} />
      ) : (
        <b aria-hidden="true">{initials}</b>
      )}
      {pictures.slice(0, tile && hover ? 2 : 1).map((p, i) => (
        <img
          key={p.url}
          className={i ? 'alternate' : ''}
          src={p.url}
          alt=""
          loading={tile ? 'lazy' : 'eager'}
          decoding="async"
          onError={() => setBroken((old) => [...old, p.url])}
        />
      ))}
      {tile && pictures[0]?.license.startsWith('Minh họa') && <small className="tile-source">Ảnh minh họa</small>}
      {failed && !tile && (
        <button
          className="retry-picture"
          onClick={() => {
            setFailed(false)
            setRetry(retry + 1)
          }}
        >
          Tải lại ảnh
        </button>
      )}
      {!tile && (
        <>
          <div>
            <small>{TYPE_LABEL[type]}</small>
            <h1>{name}</h1>
            {children}
            {!pictures.length && !failed && (
              <small role="status">
                {loaded === null && needsLookup ? 'Đang tìm ảnh…' : 'Chưa có ảnh phù hợp từ các nguồn đã kiểm tra.'}
              </small>
            )}
          </div>
          {pictures.map((p) => (
            <a key={p.url} href={p.source} target="_blank" rel="noreferrer">
              {p.license} · {p.credit} ↗
            </a>
          ))}
        </>
      )}
    </div>
  )
}
