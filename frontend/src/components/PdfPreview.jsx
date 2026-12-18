import { useEffect, useRef, useState } from 'react'
import { Maximize2, ZoomIn, ZoomOut } from 'lucide-react'
import { imageUrl } from '../api'

const TONES = {
  plain: 'border-transparent',
  ok: 'border-blue-500 bg-blue-500/10',
  good: 'border-green-500 bg-green-500/15',
  low: 'border-amber-500 bg-amber-400/20',
  bad: 'border-red-500 bg-red-500/20',
  muted: 'border-slate-300 bg-slate-300/10',
  selected: 'border-blue-700 bg-blue-600/30 ring-4 ring-blue-400/50 z-10',
}

/**
 * Drawing viewer with zoom and optional clickable boxes.
 * boxes: [{ id, bbox: [x0, y0, x1, y1], tone }] in PDF points.
 */
export default function PdfPreview({ doc, boxes = [], selectedId = null, onSelect, className = '', maxHeight, placing = false, onPlace }) {
  const [zoom, setZoom] = useState(1)
  const wrap = useRef(null)
  const { width: W, height: H } = doc.info

  useEffect(() => {
    const el = wrap.current
    const box = boxes.find((b) => b.id === selectedId)
    if (!el || !box) return
    const cx = ((box.bbox[0] + box.bbox[2]) / 2 / W) * el.scrollWidth
    const cy = ((box.bbox[1] + box.bbox[3]) / 2 / H) * el.scrollHeight
    el.scrollTo({ left: cx - el.clientWidth / 2, top: cy - el.clientHeight / 2, behavior: 'smooth' })
    // Only re-centre when the selection changes, not when box tones change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedId])

  const step = (f) => setZoom((z) => Math.min(6, Math.max(1, +(z * f).toFixed(2))))

  return (
    <div className={`relative overflow-hidden rounded-xl border border-blue-100 bg-slate-50 ${className}`}>
      <div className="absolute right-3 top-3 z-20 flex gap-1 rounded-lg border border-blue-100 bg-white/95 p-1 shadow-sm">
        <button onClick={() => step(1.4)} className="rounded p-1.5 text-slate-600 hover:bg-blue-50" title="Zoom in">
          <ZoomIn size={16} />
        </button>
        <button onClick={() => step(1 / 1.4)} className="rounded p-1.5 text-slate-600 hover:bg-blue-50" title="Zoom out">
          <ZoomOut size={16} />
        </button>
        <button onClick={() => setZoom(1)} className="rounded p-1.5 text-slate-600 hover:bg-blue-50" title="Fit to width">
          <Maximize2 size={16} />
        </button>
      </div>

      <div ref={wrap} className={`w-full overflow-auto ${maxHeight ? '' : 'h-full'}`} style={maxHeight ? { maxHeight } : undefined}>
        <div
          className={`relative ${placing ? 'cursor-crosshair' : ''}`}
          style={{ width: `${zoom * 100}%` }}
          onClick={(e) => {
            if (!placing) return
            const r = e.currentTarget.getBoundingClientRect()
            onPlace?.([((e.clientX - r.left) / r.width) * W, ((e.clientY - r.top) / r.height) * H])
          }}
        >
          <img src={imageUrl(doc.id)} alt={doc.name} className="block w-full select-none" draggable={false} />
          {boxes.map((b) => (
            <button
              key={b.id}
              onClick={() => onSelect?.(b.id)}
              title={b.id}
              className={`absolute cursor-pointer rounded-sm border-2 transition ${
                TONES[b.id === selectedId ? 'selected' : b.tone] ?? TONES.plain
              }`}
              style={{
                left: `${(b.bbox[0] / W) * 100}%`,
                top: `${(b.bbox[1] / H) * 100}%`,
                width: `${((b.bbox[2] - b.bbox[0]) / W) * 100}%`,
                height: `${((b.bbox[3] - b.bbox[1]) / H) * 100}%`,
              }}
            />
          ))}
        </div>
      </div>
    </div>
  )
}
