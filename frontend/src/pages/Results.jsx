import { useEffect, useMemo, useRef, useState } from 'react'
import { Navigate } from 'react-router-dom'
import {
  AlertTriangle, CheckCircle2, Download, FileText, Info, Loader2, PanelLeftClose, PanelLeftOpen, Plus, Send, ShieldCheck,
} from 'lucide-react'
import { addItem, askDocument, cropUrl, exportUrl } from '../api'
import PdfPreview from '../components/PdfPreview'
import Conventions from '../components/Conventions'
import ReviewTable from '../components/ReviewTable'
import { STATUS } from '../status'
import { useStore } from '../store'

const pct = (v) => (v != null ? `${Math.round(v * 100)}%` : '—')

// Nested symbols are stored outer shape first ("square+diamond"): read it as "diamond in square".
const symbolLabel = (s) => {
  if (!s) return '—'
  const [outer, inner] = s.split('+')
  return inner ? `${inner} in ${outer}` : s
}

const TABS = [
  {
    id: 'instruments', label: 'Instruments', empty: 'No instruments were read from this drawing.',
    columns: [
      { key: 'id', label: 'Ref' },
      { key: 'tag', label: 'Tag', editable: true },
      { key: 'function_letters', label: 'Function', editable: true },
      { key: 'loop_number', label: 'Loop', editable: true },
      { key: 'symbol', label: 'Symbol', render: (r) => <span className="inline-block first-letter:uppercase">{symbolLabel(r.symbol)}</span> },
      // { key: 'line_association', label: 'Possible line association', render: (r) => <LineAssoc a={r.line_association} /> },
      { key: 'evidence_decision', label: 'Evidence agreement', render: (r) => <EvidenceBadge decision={r.source === 'manual' ? 'manual' : r.evidence_decision} /> },
    ],
  },
  {
    id: 'valves', label: 'Valves', empty: 'No valves were read from this drawing.',
    columns: [
      { key: 'id', label: 'Ref' },
      { key: 'tag', label: 'Tag', editable: true },
      { key: 'type', label: 'Type', editable: true },
      { key: 'fail_position', label: 'Fail position', editable: true },
      // { key: 'line_association', label: 'Possible line association', render: (r) => <LineAssoc a={r.line_association} /> },
    ],
  },
  {
    id: 'lines', label: 'Lines', empty: 'No line numbers were read from this drawing.',
    columns: [
      { key: 'id', label: 'Ref' },
      { key: 'number', label: 'Line number', editable: true },
      { key: 'size', label: 'Size', editable: true },
      { key: 'service', label: 'Service', editable: true },
      { key: 'spec', label: 'Spec', editable: true },
    ],
  },
  {
    id: 'equipment', label: 'Equipment', empty: 'No equipment was read from this drawing.',
    columns: [
      { key: 'id', label: 'Ref' },
      { key: 'tag', label: 'Tag', editable: true },
      { key: 'description', label: 'Description', editable: true },
    ],
  },
]

function LineAssoc({ a }) {
  if (!a || a.level !== 2) return <span className="text-slate-400">—</span>
  if (a.line_number) return <span className="text-xs" title="Nearest pipe run, proximity only. Not verified.">{a.line_number}</span>
  if (a.candidates?.length) return <span className="text-xs text-amber-700" title={a.note}>one of {a.candidates.length}</span>
  return <span className="text-xs text-slate-400" title={a.note}>—</span>
}

function CoverageBanner({ cov, onRetry, retrying }) {
  if (!cov) return null
  const failedTiles = cov.tiles.filter((t) => t.status === 'failed').length
  const problems = [
    failedTiles && `${failedTiles} of ${cov.tiles.length} sheet tiles failed`,
    cov.symbols.failed && `${cov.symbols.failed} symbols could not be read (${(cov.symbols.failed_ids || []).slice(0, 6).join(', ')})`,
    cov.tables.failed && `${cov.tables.failed} tables could not be read in full`,
    cov.tables.skipped && `${cov.tables.skipped} table regions were not read (limit)`,
    cov.lines.failed && `${cov.lines.failed} text labels could not be read`,
    cov.lines.skipped_over_cap && `${cov.lines.skipped_over_cap} text labels skipped (cap)`,
  ].filter(Boolean)
  if (cov.complete) {
    return cov.notes?.length ? <p className="mt-2 text-xs text-amber-700">{cov.notes.join(' ')}</p> : null
  }
  return (
    <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
      <span>
        <strong>Extraction incomplete.</strong> {problems.join('; ')}. Lists may be missing items.
        {cov.notes?.map((n) => <span key={n} className="ml-2 text-amber-700">{n}</span>)}
      </span>
      <button onClick={onRetry} disabled={retrying} className="flex items-center gap-1.5 rounded-lg bg-red-600 px-3 py-1.5 font-medium text-white hover:bg-red-700 disabled:opacity-60">
        {retrying && <Loader2 size={14} className="animate-spin" />} Retry failed parts
      </button>
    </div>
  )
}

const BASIS_LABEL = {
  drawing_legend: 'drawing legend',
  companion_document: 'companion document',
  inferred_pattern: 'inferred from repeated symbols',
  generic_knowledge: 'generic knowledge, not on this drawing',
  engineer_confirmed: 'engineer confirmed',
  unknown: 'no definition found',
}
const STATE_LABEL = {
  approved: 'approved',
  suggestion: 'not yet approved',
  provisional: 'provisional',
  unknown: 'unknown',
}

const DECISIONS = {
  corroborated: { label: 'Both reads agree', cls: 'bg-green-50 text-green-700' },
  possible_match: { label: 'Possible match (check)', cls: 'bg-amber-50 text-amber-700' },
  conflict: { label: 'Conflicting reads', cls: 'bg-red-50 text-red-700' },
  geometry_only: { label: 'Close crop only', cls: 'bg-slate-100 text-slate-600' },
  tile_only: { label: 'Tile only', cls: 'bg-amber-50 text-amber-700' },
  manual: { label: 'Manual entry', cls: 'bg-blue-50 text-blue-700' },
}

function EvidenceBadge({ decision }) {
  const d = DECISIONS[decision]
  if (!d) return <span className="text-slate-400">—</span>
  return <span className={`whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ${d.cls}`}>{d.label}</span>
}

function EvidencePanel({ docId, rec }) {
  if (!rec) {
    return (
      <div className="grid h-full place-items-center rounded-xl border border-dashed border-blue-200 bg-blue-50/40 p-4 text-center text-sm text-slate-500">
        Select a row or a box on the drawing to see the evidence behind it.
      </div>
    )
  }
  const fu = rec.evidence?.fusion
  const rows = rec.kind === 'instrument'
    ? [
        ['Close-crop reading', rec.evidence?.geometry_tag ?? '—'],
        ['Sheet-tile reading', fu?.tile_tag ?? (fu?.decision === 'geometry_only' ? 'not seen' : '—')],
        ['Association score', fu?.score != null ? `${fu.score} (${fu.strength})` : '—'],
        ['AI double-check', rec.verify ? `${rec.verify.tag ?? 'unreadable'} (${rec.verify.agree ? 'agrees' : 'differs'})` : 'not run'],
        ['PDF text layer', rec.text_layer == null ? 'none' : rec.text_layer ? 'tag found' : 'tag not found'],
      ]
    : []
  const agreement = DECISIONS[rec.source === 'manual' ? 'manual' : rec.evidence_decision]?.label
  const method = rec.provenance ? `${rec.provenance.method}${rec.provenance.tile_id ? ` (${rec.provenance.tile_id})` : ''}` : null
  const details = [
    rec.model_confidence != null && ['AI confidence (not calibrated)', pct(rec.model_confidence)],
    agreement && ['Evidence agreement', agreement],
    rec.line_association?.level === 2 && ['Possible line association', rec.line_association.line_number ?? (rec.line_association.candidates?.join(' or ') || 'none')],
    rec.line_association?.level === 2 && ['Association basis', 'Spatial proximity (unverified)'],
    method && ['Extraction method', method],
    ['Source page', rec.page ?? 1],
    rec.bbox && ['Bounding box (pt)', rec.bbox.map((v) => Math.round(v)).join(', ')],
  ].filter(Boolean)
  return (
    <div className="h-full space-y-2 overflow-y-auto rounded-xl border border-blue-100 bg-white p-3 text-sm">
      <p className="font-semibold">{rec.tag ?? rec.number ?? rec.id} <span className="font-normal text-slate-400">{rec.id}</span></p>
      {rec.bbox && <img src={cropUrl(docId, rec.bbox)} alt="Crop of the selected item" className="max-h-32 w-full rounded border border-blue-100 bg-slate-50 object-contain" />}
      {fu?.parts && (
        <p className="text-xs text-slate-500">
          spatial {fu.parts.spatial} · tag {fu.parts.semantic} · shape {fu.parts.category} · size {fu.parts.context}
        </p>
      )}
      <dl className="space-y-1">
        {details.map(([k, v]) => (
          <div key={k} className="flex justify-between gap-3">
            <dt className="text-slate-500">{k}</dt>
            <dd className="text-right font-medium">{v}</dd>
          </div>
        ))}
        {rows.map(([k, v]) => (
          <div key={k} className="flex justify-between gap-3">
            <dt className="text-slate-500">{k}</dt>
            <dd className="text-right font-medium">{v}</dd>
          </div>
        ))}
      </dl>
      {rec.original && Object.keys(rec.original).length > 0 && (
        <p className="rounded bg-blue-50 px-2 py-1 text-xs text-blue-800">
          Edited by an engineer{rec.reviewed_at ? ` (${rec.reviewed_at.slice(0, 16).replace('T', ' ')} UTC)` : ''}. Original machine value:{' '}
          {Object.entries(rec.original).map(([k, v]) => `${k} = ${v ?? 'empty'}`).join(', ')}
        </p>
      )}
      {rec.provenance && (
        <p className="text-xs text-slate-400">
          Located by: {rec.provenance.method}{rec.provenance.tile_id ? ` (${rec.provenance.tile_id})` : ''}
          {rec.discovered_by ? `; discovered by ${rec.discovered_by.join(' + ')}` : ''}
        </p>
      )}
      {rec.line_association?.level === 2 && (
        <p className="text-xs text-slate-500">
          Nearest pipe run: {rec.line_association.line_number ?? (rec.line_association.candidates?.join(' or ') || 'no label')} (proximity only, unverified)
        </p>
      )}
      {rec.convention && (
        <div className="rounded bg-slate-50 px-2 py-1 text-xs text-slate-600">
          <p className="font-medium text-slate-700">Symbol convention (kept separate from the extracted values)</p>
          <p>
            {rec.convention.interpreted_meaning ?? 'Meaning not established'}{' '}
            <span className={rec.convention.state === 'approved' ? 'text-green-700' : 'text-amber-700'}>
              ({BASIS_LABEL[rec.convention.convention_basis] ?? 'unknown source'}; {STATE_LABEL[rec.convention.state] ?? rec.convention.state})
            </span>
          </p>
          {rec.convention.function?.map((i) => <p key={i.entry_id}>{i.text} <span className="text-slate-400">({BASIS_LABEL[i.basis]})</span></p>)}
          {rec.convention.flags?.map((f) => <p key={f} className="text-amber-700">{f}</p>)}
        </div>
      )}
      {rec.source === 'tile' && <p className="text-xs text-amber-700">Location is approximate: it comes from the sheet-tile read.</p>}
      {rec.issues?.length > 0 && (
        <ul className="list-disc space-y-0.5 pl-4 text-xs text-amber-800">
          {rec.issues.map((i, n) => <li key={n}>{i.message}</li>)}
        </ul>
      )}
    </div>
  )
}

function StatusIcon({ status }) {
  if (status === 'done') return <CheckCircle2 size={14} className="text-green-600" />
  if (status === 'processing') return <Loader2 size={14} className="animate-spin text-blue-600" />
  if (status === 'error') return <AlertTriangle size={14} className="text-red-500" />
  return <span className="h-2 w-2 rounded-full bg-slate-300" />
}

const Bar = ({ className = '' }) => <div className={`animate-pulse rounded bg-blue-100/80 ${className}`} />

function SidebarSkeleton() {
  return (
    <ul className="space-y-2">
      {[0, 1, 2].map((i) => (
        <li key={i} className="flex items-center gap-2 rounded-lg px-3 py-2.5">
          <Bar className="h-4 w-4 shrink-0" />
          <Bar className="h-4 flex-1" />
        </li>
      ))}
    </ul>
  )
}

function Checks({ checks, loading }) {
  if (loading) return <div className="space-y-2">{[0, 1, 2, 3].map((i) => <Bar key={i} className="h-12 w-full" />)}</div>
  if (!checks.length) return <p className="rounded-xl border border-blue-100 px-4 py-10 text-center text-slate-500">No problems were found by the automatic checks.</p>
  const tone = { warning: 'border-amber-200 bg-amber-50 text-amber-800', info: 'border-blue-100 bg-blue-50 text-blue-800', error: 'border-red-200 bg-red-50 text-red-700' }
  return (
    <ul className="space-y-2">
      {checks.map((c, i) => (
        <li key={i} className={`flex items-start gap-2 rounded-lg border px-4 py-3 text-sm ${tone[c.severity] ?? tone.info}`}>
          {c.severity === 'warning' ? <AlertTriangle size={16} className="mt-0.5 shrink-0" /> : <Info size={16} className="mt-0.5 shrink-0" />}
          <span>
            <span className="mr-2 text-xs font-semibold uppercase tracking-wide opacity-70">{c.kind ?? c.category}</span>
            {c.message}
            {c.refs?.length > 0 && <span className="ml-2 text-xs opacity-70">{c.refs.slice(0, 8).join(', ')}{c.refs.length > 8 ? '…' : ''}</span>}
          </span>
        </li>
      ))}
    </ul>
  )
}

function Ask({ docId, onSource }) {
  const [q, setQ] = useState('')
  const [log, setLog] = useState([])
  const [busy, setBusy] = useState(false)

  const submit = async (e) => {
    e.preventDefault()
    const question = q.trim()
    if (!question || busy) return
    setQ('')
    setBusy(true)
    try {
      const { answer, sources } = await askDocument(docId, question)
      setLog((l) => [...l, { question, answer, sources }])
    } catch (err) {
      setLog((l) => [...l, { question, answer: `Could not answer: ${err.message}` }])
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="rounded-xl border border-blue-100 p-4">
      <p className="text-sm text-slate-500">Ask about this drawing. Answers use only the extracted data and cite item references.</p>
      <div className="mt-3 space-y-3">
        {log.map((m, i) => (
          <div key={i} className="space-y-1.5 text-sm">
            <p className="ml-auto w-fit max-w-[85%] rounded-xl bg-blue-600 px-3 py-2 text-white">{m.question}</p>
            <p className="max-w-[85%] whitespace-pre-wrap rounded-xl bg-blue-50 px-3 py-2">{m.answer}</p>
            {m.sources?.length > 0 && (
              <p className="flex max-w-[85%] flex-wrap items-center gap-1.5 text-xs text-slate-500">
                Source:
                {m.sources.map((src) => (
                  <button
                    key={src.id}
                    onClick={() => onSource(src)}
                    disabled={!src.tab}
                    title={src.reviewed ? `Reviewed by an engineer (${src.reviewed})` : 'Machine extracted, not reviewed'}
                    className="rounded-full border border-blue-200 px-2 py-0.5 text-blue-700 hover:bg-blue-50 disabled:cursor-default disabled:hover:bg-transparent"
                  >
                    {src.label} · {src.id}{src.reviewed ? ' ✓' : ''}
                  </button>
                ))}
              </p>
            )}
          </div>
        ))}
        {busy && <Bar className="h-8 w-48" />}
      </div>
      <form onSubmit={submit} className="mt-4 flex gap-2">
        <input
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="e.g. Which instruments are in loop 30101?"
          className="min-w-0 flex-1 rounded-lg border border-blue-200 px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-blue-200"
        />
        <button disabled={busy || !q.trim()} className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-4 py-2 text-sm font-medium text-white hover:bg-blue-700 disabled:bg-blue-300">
          <Send size={15} /> Ask
        </button>
      </form>
    </div>
  )
}

export default function Results() {
  const docs = useStore((s) => s.docs)
  const staged = useStore((s) => s.staged)
  const processing = useStore((s) => s.processing)
  const phase = useStore((s) => s.phase)
  const error = useStore((s) => s.error)
  const selectedId = useStore((s) => s.selectedId)
  const select = useStore((s) => s.select)
  const [itemId, setItemId] = useState(null)
  const [tab, setTab] = useState('instruments')
  const [attentionOnly, setAttentionOnly] = useState(false)
  const [showRejected, setShowRejected] = useState(false)
  const [sidebarOpen, setSidebarOpen] = useState(true)
  const [verifying, setVerifying] = useState(false)
  const [retrying, setRetrying] = useState(false)
  const [placing, setPlacing] = useState(false)
  const [placed, setPlaced] = useState(null)
  const [draft, setDraft] = useState(null) // a new row being filled in at the top of the table
  const [notice, setNotice] = useState(null)
  const previewRef = useRef(null)
  const [previewH, setPreviewH] = useState(0)

  // Upload, detection and reading all start here, once the user lands on this page.
  useEffect(() => {
    const s = useStore.getState()
    if (s.staged && !s.docs.length && !s.processing) s.process()
  }, [])

  const doc = docs.find((d) => d.id === selectedId) ?? docs[0]

  // Keep the table's column names directly under the pinned block (drawing, tabs, filters), whatever its height.
  useEffect(() => {
    const el = previewRef.current
    if (!el) return undefined
    const ro = new ResizeObserver(() => setPreviewH(el.offsetHeight))
    ro.observe(el)
    return () => ro.disconnect()
  }, [doc?.id])
  const loading = phase === 'uploading' || (!doc && processing) || (doc && !['done', 'error', 'skipped'].includes(doc.status))
  const data = doc?.data
  const current = TABS.find((t) => t.id === tab)

  const rows = useMemo(() => {
    if (!data || !current) return []
    return data[tab].filter((r) => {
      if (r.status === 'rejected' && !showRejected) return false
      if (attentionOnly && !['review', 'manual'].includes(r.status)) return false
      return true
    })
  }, [data, tab, current, attentionOnly, showRejected])

  const boxes = useMemo(
    () => rows.filter((r) => r.bbox).map((r) => ({ id: r.id, bbox: r.bbox, tone: STATUS[r.status]?.tone ?? 'low' })),
    [rows],
  )

  const shownBoxes = useMemo(() => (placed ? [...boxes, { id: '__new', bbox: placed, tone: 'good' }] : boxes), [boxes, placed])

  const counts = useMemo(() => {
    if (!data) return null
    const live = (k) => data[k].filter((r) => r.status !== 'rejected')
    return {
      attention: data.instruments.filter((r) => ['review', 'manual'].includes(r.status)).length,
      totals: Object.fromEntries(TABS.map((t) => [t.id, live(t.id).length])),
    }
  }, [data])

  const closeDraft = () => {
    setDraft(null)
    setPlacing(false)
    setPlaced(null)
  }

  const saveDraft = async () => {
    const mainKey = tab === 'lines' ? 'number' : 'tag'
    if (!draft.values[mainKey]?.trim()) {
      setDraft({ ...draft, error: `Enter the ${tab === 'lines' ? 'line number' : 'tag'} first.` })
      return
    }
    setDraft({ ...draft, busy: true, error: null })
    try {
      await addItem(doc.id, { instruments: 'instrument', valves: 'valve', lines: 'line', equipment: 'equipment' }[tab], draft.values, placed)
      await useStore.getState().refresh(doc.id)
      closeDraft()
    } catch (e) {
      setDraft((d) => ({ ...d, busy: false, error: e.message }))
    }
  }

  if (!docs.length && !processing && (error || !staged)) return <Navigate to="/upload" replace />

  const onReview = (id, action, fields) => useStore.getState().review(doc.id, id, action, fields)

  const runRetry = async () => {
    setRetrying(true)
    setNotice(null)
    try {
      await useStore.getState().retry(doc.id)
    } catch (e) {
      setNotice(`Could not complete: ${e.message}`)
    } finally {
      setRetrying(false)
    }
  }

  const runVerify = async () => {
    setVerifying(true)
    setNotice(null)
    try {
      const r = await useStore.getState().verify(doc.id)
      setNotice(`AI double-check: ${r.checked} checked, ${r.agreed} read the same, ${r.disagreed} read differently.`)
    } catch (e) {
      setNotice(`Verification failed: ${e.message}`)
    } finally {
      setVerifying(false)
    }
  }

  const usage = data?.usage
  const showPreview = !['checks', 'ask', 'conventions'].includes(tab)

  return (
    <div className="flex h-full min-h-0">
      {sidebarOpen && (
        <aside className="w-64 shrink-0 overflow-y-auto border-r border-blue-100 bg-blue-50/40 p-3">
          <div className="flex items-center justify-between px-2 pb-2">
            <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Drawings</p>
            <button onClick={() => setSidebarOpen(false)} title="Hide sidebar" aria-label="Hide sidebar" className="rounded p-1 text-slate-500 hover:bg-blue-100">
              <PanelLeftClose size={16} />
            </button>
          </div>
          {!docs.length ? (
            <SidebarSkeleton />
          ) : (
            <ul className="space-y-1">
              {docs.map((d) => {
                const active = d.id === doc.id
                return (
                  <li key={d.id}>
                    <button
                      onClick={() => { select(d.id); setItemId(null) }}
                      className={`flex w-full items-center gap-2 rounded-lg px-3 py-2 text-left text-sm transition ${
                        active ? 'bg-blue-600 text-white shadow-sm' : 'text-slate-700 hover:bg-blue-100/70'
                      }`}
                    >
                      <FileText size={15} className={active ? 'text-blue-100' : 'text-blue-600'} />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate" title={d.name}>{d.name}</span>
                        {d.page_type && d.page_type !== 'pid' && (
                          <span className={`text-xs ${active ? 'text-blue-100' : 'text-slate-500'}`}>
                            {d.page_type === 'legend' ? 'looks like a legend page' : 'notes or reference page'}
                          </span>
                        )}
                      </span>
                      <StatusIcon status={d.status} />
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </aside>
      )}

      <main className="relative min-w-0 flex-1 overflow-y-auto px-5 pb-5">
        {!sidebarOpen && (
          <button onClick={() => setSidebarOpen(true)} title="Show sidebar" aria-label="Show sidebar" className="absolute left-3 top-3 z-30 grid h-8 w-8 place-items-center rounded-lg border border-blue-100 bg-white text-slate-600 shadow-sm hover:bg-blue-50">
            <PanelLeftOpen size={16} />
          </button>
        )}

        <div className={`flex flex-wrap items-center justify-between gap-3 pt-5 ${sidebarOpen ? '' : 'pl-10'}`}>
          {doc ? <h1 className="min-w-0 truncate text-lg font-semibold" title={doc.name}>{doc.name}</h1> : <Bar className="h-6 w-72" />}
          {data && (
            <div className="flex items-center gap-3 text-xs text-slate-500">
              
              <a href={exportUrl([doc.id])} className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-blue-700">
                <Download size={15} /> Export Excel
              </a>
              {docs.length > 1 && (
                <a href={exportUrl(docs.filter((d) => d.status === 'done').map((d) => d.id))} className="rounded-lg border border-blue-200 px-3 py-1.5 text-sm font-medium text-blue-700 hover:bg-blue-50">
                  Export all
                </a>
              )}
            </div>
          )}
        </div>

        {doc?.status === 'skipped' && (
          <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-blue-200 bg-blue-50 px-4 py-3 text-sm text-blue-800">
            <span>
              This page looks like notes or a reference sheet, so it was not processed automatically. Processing it runs the full
              extraction on this page and uses model budget.
            </span>
            <button onClick={runRetry} disabled={retrying} className="flex items-center gap-1.5 rounded-lg bg-blue-600 px-3 py-1.5 font-medium text-white hover:bg-blue-700 disabled:opacity-60">
              {retrying && <Loader2 size={14} className="animate-spin" />} Process this page
            </button>
          </div>
        )}

        {doc?.status === 'error' && (
          <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
            <span>This drawing could not be processed{doc.message ? `: ${doc.message}` : '.'}</span>
            <button onClick={runRetry} disabled={retrying} className="flex items-center gap-1.5 rounded-lg bg-red-600 px-3 py-1.5 font-medium text-white hover:bg-red-700 disabled:opacity-60">
              {retrying && <Loader2 size={14} className="animate-spin" />} Try again
            </button>
          </div>
        )}

        {data && <CoverageBanner cov={data.coverage} onRetry={runRetry} retrying={retrying} />}
        {/* Everything an engineer needs while scrolling the rows stays pinned together: the drawing, the tabs,
            the filters and actions, and (inside the table) the column names. */}
        <div
          ref={previewRef}
          className="sticky top-0 z-40 -mx-5 bg-white/85 px-5 pt-3 shadow-[0_10px_18px_-14px_rgba(30,64,175,0.45)] backdrop-blur-md"
        >
          {showPreview && (
            <div className="grid gap-3 lg:grid-cols-[1fr_300px]">
              {doc ? (
                <PdfPreview
                  doc={doc}
                  boxes={shownBoxes}
                  selectedId={itemId}
                  onSelect={setItemId}
                  className="h-[34vh] min-h-[210px]"
                  placing={placing}
                  onPlace={([x, y]) => { setPlaced([x - 14, y - 14, x + 14, y + 14]); setPlacing(false) }}
                />
              ) : staged?.url ? (
                <iframe
                  title={staged.file.name}
                  src={`${staged.url}#toolbar=0&navpanes=0`}
                  className="block h-[34vh] min-h-[210px] w-full rounded-xl border border-blue-100 bg-slate-50"
                />
              ) : (
                <div className="grid h-[34vh] min-h-[210px] animate-pulse place-items-center rounded-xl border border-blue-100 bg-blue-50/70 text-sm text-blue-400">
                  Batch drawings appear here as soon as they are uploaded
                </div>
              )}
              <div className="hidden h-[34vh] min-h-[210px] lg:block">
                <EvidencePanel docId={doc?.id} rec={data?.[tab]?.find((r) => r.id === itemId)} />
              </div>
            </div>
          )}

          <div className={`${showPreview ? 'mt-2' : ''} flex flex-wrap gap-1 border-b border-blue-100`}>
            {[...TABS, { id: 'checks', label: 'Checks' }, { id: 'conventions', label: 'Drawing conventions' }, { id: 'ask', label: 'Ask' }].map((t) => (
              <button
                key={t.id}
                onClick={() => { setTab(t.id); setItemId(null); closeDraft() }}
                className={`-mb-px border-b-2 px-4 py-2 text-sm font-medium transition ${
                  tab === t.id ? 'border-blue-600 text-blue-700' : 'border-transparent text-slate-500 hover:text-blue-700'
                }`}
              >
                {t.label}
                {t.id === 'checks' && data?.checks?.length > 0 && (
                  <span className="ml-1.5 rounded-full bg-amber-100 px-1.5 text-xs text-amber-700">{data.checks.length}</span>
                )}
              </button>
            ))}
          </div>

          {current && (
            <div className="flex flex-wrap items-center justify-between gap-3 py-2">
              <div className="flex items-center gap-4 text-sm text-slate-600">
                <label className="flex cursor-pointer items-center gap-2">
                  <input type="checkbox" checked={attentionOnly} onChange={(e) => setAttentionOnly(e.target.checked)} className="accent-blue-600" />
                  Needs attention only
                </label>
                <label className="flex cursor-pointer items-center gap-2">
                  <input type="checkbox" checked={showRejected} onChange={(e) => setShowRejected(e.target.checked)} className="accent-blue-600" />
                  Show rejected
                </label>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {data && (
                  <button
                    onClick={() => setDraft({ values: {}, busy: false, error: null })}
                    disabled={Boolean(draft)}
                    className="flex items-center gap-1.5 rounded-lg border border-blue-200 px-3 py-1.5 text-sm font-medium text-blue-700 hover:bg-blue-50 disabled:opacity-50"
                  >
                    <Plus size={15} /> Add a missing {{ instruments: 'instrument', valves: 'valve', lines: 'line', equipment: 'equipment' }[tab]}
                  </button>
                )}
                {tab === 'instruments' && data && (
                  <button
                    onClick={runVerify}
                    disabled={verifying || !counts?.attention}
                    title="Read each uncertain instrument a second time at higher resolution"
                    className="flex items-center gap-1.5 rounded-lg border border-blue-200 px-3 py-1.5 text-sm font-medium text-blue-700 hover:bg-blue-50 disabled:opacity-50"
                  >
                    {verifying ? <Loader2 size={15} className="animate-spin" /> : <ShieldCheck size={15} />}
                    Double-check uncertain tags
                  </button>
                )}
              </div>
            </div>
          )}
        </div>

        {current && (
          <>
            {notice && <p className="mt-2 text-sm text-slate-600">{notice}</p>}
            <div className="mt-1">
              <ReviewTable
                columns={current.columns}
                rows={rows}
                loading={loading}
                selectedId={itemId}
                onSelect={setItemId}
                onReview={onReview}
                empty={current.empty}
                stickyTop={previewH}
                draft={draft && {
                  values: draft.values,
                  busy: draft.busy,
                  error: draft.error,
                  placing,
                  placed,
                  onChange: (k, v) => setDraft((d) => ({ ...d, values: { ...d.values, [k]: v }, error: null })),
                  onPlace: () => setPlacing(true),
                  onCancelPlace: () => setPlacing(false),
                  onSave: saveDraft,
                  onCancel: closeDraft,
                }}
              />
            </div>
          </>
        )}

        {tab === 'checks' && <div className="mt-4"><Checks checks={data?.checks ?? []} loading={loading} /></div>}
        {tab === 'conventions' && doc && <Conventions key={doc.id} docId={doc.id} />}
        {tab === 'ask' && doc && <div className="mt-4"><Ask key={doc.id} docId={doc.id} onSource={(src) => { setTab(src.tab); setItemId(src.id) }} /></div>}
      </main>
    </div>
  )
}
