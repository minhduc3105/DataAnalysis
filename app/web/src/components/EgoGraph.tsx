import cytoscape from 'cytoscape'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Maximize, Minimize, Minus, Plus, Scan } from 'lucide-react'
import type { Neighbor } from '../api'
import { RELATION_LABEL, TYPE_COLOR } from '../labels'

export type Vertex = {
  id: string
  name: string
  type: string
  pagerank?: number | null
  community?: number | null
  x?: number
  y?: number
}
export type Line = { source: string; target: string; relation: string; relation_id: string; weight?: number | null }
type Props = {
  nodes: Vertex[]
  edges: Line[]
  center?: string
  hidden: string[]
  selected?: string
  focus?: string
  onEdge: (id: string) => void
  onNode: (id: string) => void
}

export function GraphCanvas({ nodes, edges, center, hidden, selected, focus, onEdge, onNode }: Props) {
  const host = useRef<HTMLDivElement>(null)
  const graph = useRef<cytoscape.Core | null>(null)
  const actions = useRef({ zoom: (_factor: number) => {}, fit: () => {} })
  const events = useRef({ onNode, onEdge })
  useEffect(() => {
    events.current = { onNode, onEdge }
  }, [onNode, onEdge])
  const [wide, setWide] = useState(false)
  const tip = useRef<HTMLDivElement>(null)
  const percent = useRef<HTMLOutputElement>(null)
  useEffect(() => {
    if (!wide) return
    const exit = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setWide(false)
    }
    window.addEventListener('keydown', exit)
    return () => window.removeEventListener('keydown', exit)
  }, [wide])
  useEffect(() => {
    const el = host.current!
    const max = Math.max(0.000001, ...nodes.map((n) => n.pagerank ?? 0))
    const large = nodes.length > 500
    const cy = cytoscape({
      container: el,
      pixelRatio: large ? 1 : Math.min(window.devicePixelRatio, 2),
      hideEdgesOnViewport: large,
      textureOnViewport: large,
      boxSelectionEnabled: false,
      minZoom: 0.008,
      maxZoom: 5,
      layout: { name: 'preset', padding: 36 },
      elements: [
        ...nodes.map((n, i) => {
          const main = n.id === center
          const angle = i * 2.39996323
          const radius = main ? 0 : (nodes.length <= 6 ? 120 : 72) * Math.sqrt(i + 1)
          const color =
            !center && n.type === 'Person'
              ? n.community == null
                ? '#8794a8'
                : 'hsl(' + ((n.community * 137.5) % 360) + ',62%,51%)'
              : TYPE_COLOR[n.type]
          return {
            data: {
              id: n.id,
              label: n.name,
              color: color ?? '#8794a8',
              size: main ? 84 : (large ? 46 : 31) + 30 * Math.sqrt((n.pagerank ?? 0) / max),
              shape: n.type === 'Show' ? 'diamond' : 'ellipse',
            },
            position: { x: n.x ?? radius * Math.cos(angle) * 1.48, y: n.y ?? radius * Math.sin(angle) },
            classes: main ? 'center' : i < 12 ? 'lead' : '',
          }
        }),
        ...edges.map((e) => ({
          data: {
            id: 'edge:' + e.relation_id,
            source: e.source,
            target: e.target,
            label: RELATION_LABEL[e.relation] ?? e.relation,
            width: (large ? 1 : 2.2) + Math.min(4, Math.log1p(e.weight ?? 0)),
            arrow: ['COLLABORATED_WITH', 'DISPUTED_WITH'].includes(e.relation) ? 'none' : 'triangle',
          },
          classes: e.relation === 'DISPUTED_WITH' ? 'dispute' : '',
        })),
      ],
    })
    graph.current = cy
    function style() {
      const dark = document.documentElement.dataset.theme === 'dark'
      const bg = dark ? '#222c28' : '#f7f9fb',
        ink = dark ? '#f9fafb' : '#152238',
        line = dark ? '#657480' : '#b6c3cf',
        accent = dark ? '#ff9986' : '#bd3528'
      cy.style()
        .clear()
        .selector('node')
        .style({
          'background-color': 'data(color)',
          shape: (n) => n.data('shape'),
          width: 'data(size)',
          height: 'data(size)',
          label: 'data(label)',
          color: ink,
          'font-family': 'Be Vietnam Pro, sans-serif',
          'font-size': 17,
          'min-zoomed-font-size': 11,
          'text-valign': 'bottom',
          'text-margin-y': 5,
          'text-wrap': 'ellipsis',
          'text-max-width': '155px',
          'text-background-color': bg,
          'text-background-opacity': 0.94,
          'text-background-padding': '3px',
          'border-color': bg,
          'border-width': 3,
        })
        .selector('node.lead')
        .style({ 'font-size': center ? (nodes.length <= 6 ? 18 : 29) : 23, 'min-zoomed-font-size': 7 })
        .selector('node.center')
        .style({
          'font-weight': 'bold',
          'font-size': nodes.length < 12 ? 21 : 32,
          'text-wrap': 'wrap',
          'text-max-width': nodes.length < 12 ? '224px' : '350px',
          'text-overflow-wrap': 'whitespace',
          'min-zoomed-font-size': 0,
          'border-width': 6,
          'border-color': '#a4b4fa',
        })
        .selector('node.hot,node.picked')
        .style({ 'text-wrap': 'wrap', 'text-max-width': '320px' })
        .selector('edge')
        .style({
          'line-color': line,
          width: 'data(width)',
          'curve-style': large ? 'straight' : 'bezier',
          'target-arrow-shape': (e) => e.data('arrow'),
          'target-arrow-color': line,
          'arrow-scale': 1,
        })
        .selector('edge.dispute')
        .style({ 'line-style': 'dashed', 'line-color': '#cd7547' })
        .selector('edge.hot,edge.picked')
        .style({
          'line-color': accent,
          'target-arrow-color': accent,
          width: 4,
          label: 'data(label)',
          'font-size': 18,
          color: accent,
          'text-background-color': bg,
          'text-background-opacity': 1,
          'text-background-padding': '4px',
          'z-index': 9,
        })
        .selector('node.hot,node.picked')
        .style({ 'border-color': accent, 'border-width': 5, 'font-size': 24, 'min-zoomed-font-size': 0, 'z-index': 10 })
        .selector('.faded')
        .style({ opacity: 0.16 })
        .selector('.off')
        .style({ display: 'none' })
        .update()
    }
    style()
    const observer = new MutationObserver(style)
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
    let frame = 0,
      target = cy.zoom(),
      anchor = { x: 0, y: 0 },
      base = cy.zoom()
    const reduced = matchMedia('(prefers-reduced-motion: reduce)')
    const report = () => {
      if (percent.current) percent.current.value = Math.round((cy.zoom() / base) * 100) + '%'
    }
    // For dense views, composite the existing canvas during a wheel burst.
    // Commit the accumulated camera once, including any change of pointer anchor.
    let preview: { level: number; dx: number; dy: number } | null = null
    function commit() {
      if (!preview) return
      const { level, dx, dy } = preview
      preview = null
      const ratio = level / cy.zoom()
      const pan = cy.pan()
      el.style.transform = ''
      cy.viewport({ zoom: level, pan: { x: pan.x * ratio + dx, y: pan.y * ratio + dy } })
    }
    function stop() {
      cancelAnimationFrame(frame)
      frame = 0
      commit()
      target = cy.zoom()
    }
    function tick() {
      const current = preview?.level ?? cy.zoom()
      const done = reduced.matches || Math.abs(target - current) < current * 0.003
      const level = done ? target : current + (target - current) * 0.3
      if (large) {
        const ratio = level / current
        const dx = anchor.x + ((preview?.dx ?? 0) - anchor.x) * ratio
        const dy = anchor.y + ((preview?.dy ?? 0) - anchor.y) * ratio
        preview = { level, dx, dy }
        if (done) commit()
        else {
          el.style.transform = 'translate(' + dx + 'px,' + dy + 'px) scale(' + level / cy.zoom() + ')'
          if (percent.current) percent.current.value = Math.round((level / base) * 100) + '%'
        }
      } else cy.zoom({ level, renderedPosition: anchor })
      frame = done ? 0 : requestAnimationFrame(tick)
    }
    function zoom(factor: number, x = cy.width() / 2, y = cy.height() / 2) {
      anchor = { x, y }
      target = Math.min(cy.maxZoom(), Math.max(cy.minZoom(), (frame ? target : cy.zoom()) * factor))
      if (!frame) frame = requestAnimationFrame(tick)
    }
    function wheel(e: WheelEvent) {
      e.preventDefault()
      e.stopPropagation()
      const box = el.parentElement!.getBoundingClientRect()
      const delta = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? box.height : 1)
      zoom(
        Math.exp(Math.max(-0.36, Math.min(0.36, -delta * (e.ctrlKey ? 0.009 : 0.002)))),
        e.clientX - box.left,
        e.clientY - box.top,
      )
    }
    function fit() {
      stop()
      cy.fit(cy.elements(':visible'), 38)
      if (center && nodes.length <= 6 && cy.zoom() > 1.12) {
        cy.zoom(1.12)
        cy.center(cy.elements(':visible'))
      }
      base = cy.zoom()
      report()
    }
    actions.current = { zoom, fit }
    cy.on('zoom', report)
    const container = el.parentElement!
    container.addEventListener('wheel', wheel, { capture: true, passive: false })
    container.addEventListener('pointerdown', stop, true)
    const resize = new ResizeObserver(() => {
      cy.resize()
      if (!cy.destroyed()) fit()
    })
    resize.observe(el)
    cy.on('mouseover', 'node,edge', (e) => {
      if (frame || !tip.current) return
      e.target.addClass('hot')
      tip.current.textContent = e.target.isNode()
        ? e.target.data('label')
        : [e.target.source().data('label'), e.target.data('label'), e.target.target().data('label')].join(' · ')
    })
    cy.on('mouseout', 'node,edge', (e) => {
      e.target.removeClass('hot')
      if (tip.current) tip.current.textContent = ''
    })
    cy.on('tap', (e) => {
      if (!center && e.target === cy) events.current.onNode('')
    })
    cy.on('tap', 'edge', (e) => events.current.onEdge(e.target.id().slice(5)))
    cy.on('tap', 'node', (e) => events.current.onNode(e.target.id()))
    return () => {
      stop()
      resize.disconnect()
      observer.disconnect()
      container.removeEventListener('wheel', wheel, true)
      container.removeEventListener('pointerdown', stop, true)
      cy.destroy()
      graph.current = null
    }
  }, [nodes, edges, center])
  useEffect(() => {
    const cy = graph.current!
    const excluded = new Set(hidden),
      connected = new Set([center])
    cy.batch(() => {
      edges.forEach((e) => {
        const off = excluded.has(e.relation)
        cy.getElementById('edge:' + e.relation_id).toggleClass('off', off)
        if (!off) {
          connected.add(e.source)
          connected.add(e.target)
        }
      })
      cy.nodes().forEach((n) => {
        n.toggleClass('off', !!center && !connected.has(n.id()))
      })
    })
  }, [hidden, edges, nodes, center])
  useEffect(() => {
    const cy = graph.current!
    cy.elements('.picked').removeClass('picked')
    if (selected)
      cy.getElementById('edge:' + selected)
        .addClass('picked')
        .connectedNodes()
        .addClass('picked')
    cy.elements('.faded').removeClass('faded')
    if (focus) {
      const n = cy.getElementById(focus)
      n.addClass('picked')
      cy.elements().difference(n.closedNeighborhood()).addClass('faded')
    }
  }, [selected, focus, nodes, edges])
  useEffect(() => {
    if (!focus) return
    const cy = graph.current!,
      node = cy.getElementById(focus)
    if (node.length)
      cy.stop().animate({
        center: { eles: node },
        zoom: Math.max(cy.zoom(), 0.85),
        duration: matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 260,
      })
  }, [focus, nodes, edges])
  return (
    <div className={'radar-map' + (wide ? ' expanded' : '')}>
      <div
        ref={host}
        className="absolute inset-0"
        tabIndex={0}
        aria-label="Đồ thị. Dùng phím cộng, trừ để thu phóng, phím 0 để vừa khung."
        onKeyDown={(e) => {
          if (e.key === '0') actions.current.fit()
          if (['+', '=', '-'].includes(e.key)) actions.current.zoom(e.key === '-' ? 0.75 : 1.33)
          if (e.key.startsWith('Arrow')) {
            e.preventDefault()
            graph.current?.panBy({
              x: e.key === 'ArrowLeft' ? 40 : e.key === 'ArrowRight' ? -40 : 0,
              y: e.key === 'ArrowUp' ? 40 : e.key === 'ArrowDown' ? -40 : 0,
            })
          }
        }}
      />
      <div className="map-tools">
        <button title="Phóng to" onClick={() => actions.current.zoom(1.4)}>
          <Plus />
        </button>
        <output ref={percent}>100%</output>
        <button title="Thu nhỏ" onClick={() => actions.current.zoom(1 / 1.4)}>
          <Minus />
        </button>
        <button title="Vừa khung" onClick={() => actions.current.fit()}>
          <Scan />
        </button>
        <button title={wide ? 'Thu gọn' : 'Toàn màn hình'} onClick={() => setWide(!wide)}>
          {wide ? <Minimize /> : <Maximize />}
        </button>
      </div>
      <div ref={tip} className="map-tip" />
      <small>Cuộn để thu phóng · Kéo để di chuyển</small>
    </div>
  )
}

export function EgoGraph({
  center,
  neighbors,
  hidden,
  selected,
  onSelect,
}: {
  center: Vertex
  neighbors: Neighbor[]
  hidden: string[]
  selected?: string
  onSelect: (n: Neighbor) => void
}) {
  const nodes = useMemo(
    () => [center, ...new Map(neighbors.filter((n) => n.id !== center.id).map((n) => [n.id, n])).values()],
    [center, neighbors],
  )
  const edges = useMemo(
    () =>
      neighbors.map((n) => ({ ...n, source: n.outgoing ? center.id : n.id, target: n.outgoing ? n.id : center.id })),
    [center, neighbors],
  )
  return (
    <GraphCanvas
      nodes={nodes}
      edges={edges}
      center={center.id}
      hidden={hidden}
      selected={selected}
      onEdge={(id) => {
        const edge = neighbors.find((n) => n.relation_id === id)
        if (edge) onSelect(edge)
      }}
      onNode={(id) => {
        const hits = neighbors.filter((n) => n.id === id && !hidden.includes(n.relation))
        if (hits.length) onSelect(hits[(hits.findIndex((n) => n.relation_id === selected) + 1) % hits.length])
      }}
    />
  )
}
