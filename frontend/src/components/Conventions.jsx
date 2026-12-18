import { useEffect, useState } from 'react'
import { Check, Loader2, Pencil, Plus, RotateCcw, Save, Search, ShieldCheck, X } from 'lucide-react'
import {
  addLegendEntry, approveLegend, cloneLegend, cropUrl, discoverLegend, getLegend, legendEntry, linkLegend, unlinkLegend,
} from '../api'

const CATEGORIES = [
  ['instrument_symbol', 'Instrument symbols'],
  ['valve_symbol', 'Valve symbols'],
  ['equipment_symbol', 'Equipment symbols'],
  ['line_style', 'Line styles'],
  ['abbreviation', 'Abbreviations'],
  ['tag_convention', 'Tag conventions'],
  ['note', 'Drawing notes'],
]

const SOURCE = {
  drawing_legend: { label: 'Drawing legend', cls: 'bg-green-50 text-green-700' },
  companion_document: { label: 'Companion document', cls: 'bg-green-50 text-green-700' },
  project_reference: { label: 'Companion document', cls: 'bg-green-50 text-green-700' },
  engineer_confirmed: { label: 'Engineer confirmed', cls: 'bg-blue-50 text-blue-700' },
  inferred_pattern: { label: 'Repeated pattern (inferred)', cls: 'bg-amber-50 text-amber-700' },
  generic_knowledge: { label: 'Generic knowledge, not on this drawing', cls: 'bg-slate-100 text-slate-600' },
  unknown: { label: 'Unknown', cls: 'bg-slate-100 text-slate-500' },
}

const STATUS = {
  suggested: { label: 'Suggested', cls: 'bg-amber-50 text-amber-700' },
  accepted: { label: 'Accepted', cls: 'bg-green-50 text-green-700' },
  edited: { label: 'Edited', cls: 'bg-blue-50 text-blue-700' },
  rejected: { label: 'Rejected', cls: 'bg-slate-100 text-slate-500' },
}

const EDIT_FIELDS = [
  ['term', 'Term'],
  ['normalized_meaning', 'Meaning'],
  ['symbol_description', 'Symbol looks like'],
  ['shape_hint', 'Shape'],
]

export default function Conventions({ docId }) {
  const [state, setState] = useState(null)
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState(null)
  const [editing, setEditing] = useState(null)
  const [adding, setAdding] = useState(null)

  useEffect(() => {
    let alive = true
    getLegend(docId)
      .then((s) => alive && setState(s))
      .catch((e) => alive && setMessage(e.message))
    return () => { alive = false }
  }, [docId])

  const run = async (fn) => {
    setBusy(true)
    setMessage(null)
    try {
      const res = await fn()
      if (res) setState(res)
      return res
    } catch (e) {
      setMessage(e.message)
      return null
    } finally {
      setBusy(false)
    }
  }

  const discover = async () => {
    const res = await run(() => discoverLegend(docId))
    if (res?.message) setMessage(res.message)
  }

  const prof = state?.profile
  const entries = prof?.entries ?? []
  // A profile linked from another document is shared, so it is read-only here until it is copied.
  const readOnly = Boolean(state?.linked_from)

  const saveEdit = async () => {
    const { id, values } = editing
    setEditing(null)
    await run(() => legendEntry(docId, id, 'edit', values))
  }

  const saveNew = async () => {
    const body = adding
    setAdding(null)
    await run(() => addLegendEntry(docId, body))
  }

  if (!state) return <div className="mt-4 h-24 animate-pulse rounded-xl bg-blue-50" />

  const statusLine = state.mode === 'provisional'
    ? 'No legend was found. The entries below come from repeated symbols in this drawing and from general practice. They are provisional and say so: none of them was stated by this drawing.'
    : {
        none: 'No conventions yet. Process the drawing, or search for a legend. Extraction does not depend on it.',
        not_found: 'No legend was found in this document. Extraction continues without project conventions.',
        failed: 'The legend search failed. Extraction is not affected.',
        suggested: 'A legend was read. Its definitions are suggestions until an engineer approves them.',
        approved: 'Approved by an engineer. Accepted and edited definitions are used as project context.',
      }[state.status]

  return (
    <div className="mt-4 space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-blue-100 px-4 py-3">
        <div className="min-w-0 text-sm">
          <p className="font-semibold">
            Legend status:{' '}
            <span className={state.status === 'approved' ? 'text-green-700' : state.status === 'suggested' ? 'text-amber-700' : 'text-slate-500'}>
              {state.mode === 'provisional' ? 'provisional only' : { none: 'not searched', not_found: 'not found', failed: 'search failed', suggested: 'needs review', approved: 'approved' }[state.status]}
            </span>
          </p>
          <p className="text-slate-500">{statusLine}</p>
          {prof && (
            <p className="text-xs text-slate-400">
              Source: {prof.source_filename}, page {prof.source_page + 1}
              {prof.extraction_confidence != null ? ` · model confidence ${Math.round(prof.extraction_confidence * 100)}% (not calibrated)` : ''}
            </p>
          )}
        </div>
        <div className="flex gap-2">
          <button onClick={discover} disabled={busy} className="flex items-center gap-1.5 rounded-lg border border-blue-200 px-3 py-1.5 text-sm font-medium text-blue-700 hover:bg-blue-50 disabled:opacity-50">
            {busy ? <Loader2 size={15} className="animate-spin" /> : <Search size={15} />} {prof ? 'Search again' : 'Find legend'}
          </button>
          {prof && !readOnly && (
            <button
              onClick={() => run(() => approveLegend(docId, prof.approval_status !== 'approved'))}
              disabled={busy}
              className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium text-white disabled:opacity-50 ${prof.approval_status === 'approved' ? 'bg-slate-500 hover:bg-slate-600' : 'bg-blue-600 hover:bg-blue-700'}`}
            >
              <ShieldCheck size={15} /> {prof.approval_status === 'approved' ? 'Withdraw approval' : 'Approve conventions'}
            </button>
          )}
        </div>
      </div>
      {message && <p className="text-sm text-amber-700">{message}</p>}

      {state.candidates?.map((c) => (
        <div key={c.source_id} className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-800">
          <span>
            The document <strong>{c.name}</strong> was uploaded with this drawing and contains a legend ({c.entries} definitions).
            It is not used until you confirm that it belongs to the same project.
          </span>
          <button disabled={busy} onClick={() => run(() => linkLegend(docId, c.source_id))} className="rounded-lg bg-amber-600 px-3 py-1.5 font-medium text-white hover:bg-amber-700 disabled:opacity-50">
            Confirm same project
          </button>
        </div>
      ))}
      {state.linked_from && (
        <p className="text-xs text-slate-500">
          Using the shared legend from “{state.linked_from.name}”. It is read-only here, so editing it cannot change another drawing.{' '}
          <button className="text-blue-700 underline" onClick={() => run(() => cloneLegend(docId))}>Copy to this drawing to edit</button>{' · '}
          <button className="text-blue-700 underline" onClick={() => run(() => unlinkLegend(docId, state.linked_from.id))}>Stop using it</button>
        </p>
      )}

      {prof?.regions?.length > 0 && (
        <div className="grid gap-3 md:grid-cols-2">
          {prof.regions.map((r) => (
            <figure key={r.id} className="rounded-xl border border-blue-100 p-2">
              <img
                src={cropUrl(r.source_doc_id, r.bbox, 6, 160) + `&page=${r.source_page}`}
                alt={`Legend region ${r.title ?? r.id}`}
                className="max-h-64 w-full rounded bg-slate-50 object-contain"
              />
              <figcaption className="mt-1 text-xs text-slate-500">
                {r.title ?? 'Legend'} · page {r.source_page + 1} · found by {r.method.replace('_', ' ')}
              </figcaption>
            </figure>
          ))}
        </div>
      )}

      {CATEGORIES.map(([cat, label]) => {
        const rows = entries.filter((e) => e.category === cat)
        if (!rows.length) return null
        return (
          <section key={cat}>
            <h3 className="mb-1.5 text-sm font-semibold text-slate-700">{label}</h3>
            <div className="overflow-x-clip rounded-xl border border-blue-100">
              <table className="w-full text-left text-sm">
                <thead className="bg-blue-50 text-xs uppercase tracking-wide text-slate-600">
                  <tr>
                    <th className="px-4 py-2">Term</th>
                    <th className="px-4 py-2">Legend wording</th>
                    <th className="px-4 py-2">Normalised meaning</th>
                    <th className="px-4 py-2">Source</th>
                    <th className="px-4 py-2">Status</th>
                    <th className="px-4 py-2 text-right">Review</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-blue-50">
                  {rows.map((e) => {
                    const isEditing = editing?.id === e.id
                    const st = STATUS[e.status]
                    return (
                      <tr key={e.id} className={`align-top ${e.status === 'rejected' ? 'opacity-50' : ''}`}>
                        <td className="px-4 py-2 font-medium">
                          {isEditing ? (
                            <input value={editing.values.term ?? ''} onChange={(ev) => setEditing({ ...editing, values: { ...editing.values, term: ev.target.value } })} className="w-full min-w-[70px] rounded border border-blue-300 px-2 py-1 text-sm" />
                          ) : (e.term ?? '—')}
                        </td>
                        <td className="px-4 py-2 text-slate-600">
                          {e.original_text}
                          {e.symbol_description && <span className="block text-xs text-slate-400">{e.symbol_description}{e.shape_hint ? ` · ${e.shape_hint}` : ''}</span>}
                        </td>
                        <td className="px-4 py-2">
                          {isEditing ? (
                            <input value={editing.values.normalized_meaning ?? ''} onChange={(ev) => setEditing({ ...editing, values: { ...editing.values, normalized_meaning: ev.target.value } })} className="w-full min-w-[160px] rounded border border-blue-300 px-2 py-1 text-sm" />
                          ) : (
                            <>
                              {e.normalized_meaning ?? <span className="text-slate-400">not stated</span>}
                              {e.original_values && <span className="block text-xs text-slate-400">was: {Object.values(e.original_values).filter(Boolean).join(', ') || 'empty'}</span>}
                            </>
                          )}
                        </td>
                        <td className="px-4 py-2"><span className={`whitespace-nowrap rounded-full px-2 py-0.5 text-xs ${(SOURCE[e.source_kind] ?? SOURCE.unknown).cls}`}>{(SOURCE[e.source_kind] ?? SOURCE.unknown).label}</span></td>
                        <td className="px-4 py-2"><span className={`whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ${st.cls}`}>{st.label}</span></td>
                        <td className="whitespace-nowrap px-4 py-2 text-right">
                          {readOnly ? (
                            <span className="text-xs text-slate-400">shared</span>
                          ) : isEditing ? (
                            <>
                              <button onClick={saveEdit} title="Save" className="rounded p-1.5 text-blue-700 hover:bg-blue-100"><Save size={15} /></button>
                              <button onClick={() => setEditing(null)} title="Cancel" className="rounded p-1.5 text-slate-500 hover:bg-slate-100"><X size={15} /></button>
                            </>
                          ) : (
                            <>
                              {e.status === 'suggested' && <button disabled={busy} onClick={() => run(() => legendEntry(docId, e.id, 'accept'))} title="Accept" className="rounded p-1.5 text-green-600 hover:bg-green-50"><Check size={15} /></button>}
                              {e.status !== 'rejected' && (
                                <button disabled={busy} onClick={() => setEditing({ id: e.id, values: Object.fromEntries(EDIT_FIELDS.map(([k]) => [k, e[k] ?? ''])) })} title="Edit" className="rounded p-1.5 text-blue-600 hover:bg-blue-50"><Pencil size={15} /></button>
                              )}
                              {e.status === 'suggested' && <button disabled={busy} onClick={() => run(() => legendEntry(docId, e.id, 'reject'))} title="Reject" className="rounded p-1.5 text-red-500 hover:bg-red-50"><X size={15} /></button>}
                              {e.status !== 'suggested' && <button disabled={busy} onClick={() => run(() => legendEntry(docId, e.id, 'reset'))} title="Undo" className="rounded p-1.5 text-slate-500 hover:bg-slate-100"><RotateCcw size={15} /></button>}
                            </>
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          </section>
        )
      })}

      {adding ? (
        <div className="grid gap-2 rounded-xl border border-blue-200 bg-blue-50/40 p-3 md:grid-cols-[170px_140px_1fr_auto]">
          <select value={adding.category} onChange={(e) => setAdding({ ...adding, category: e.target.value })} className="rounded border border-blue-200 px-2 py-1.5 text-sm">
            {CATEGORIES.map(([k, l]) => <option key={k} value={k}>{l}</option>)}
          </select>
          <input placeholder="Term, e.g. PIT" value={adding.term} onChange={(e) => setAdding({ ...adding, term: e.target.value })} className="rounded border border-blue-200 px-2 py-1.5 text-sm" />
          <input placeholder="Definition, as the legend words it" value={adding.original_text} onChange={(e) => setAdding({ ...adding, original_text: e.target.value })} className="rounded border border-blue-200 px-2 py-1.5 text-sm" />
          <div className="flex gap-1">
            <button onClick={saveNew} disabled={!adding.original_text.trim()} className="rounded-lg bg-blue-600 px-3 py-1.5 text-sm font-medium text-white disabled:bg-blue-300">Add</button>
            <button onClick={() => setAdding(null)} className="rounded-lg border border-blue-200 px-3 py-1.5 text-sm text-slate-600">Cancel</button>
          </div>
        </div>
      ) : readOnly ? null : (
        <button onClick={() => setAdding({ category: 'abbreviation', term: '', original_text: '' })} className="flex items-center gap-1.5 text-sm font-medium text-blue-700 hover:text-blue-800">
          <Plus size={15} /> Add a missing definition
        </button>
      )}

      {state.history?.length > 0 && (
        <details className="text-xs text-slate-500">
          <summary className="cursor-pointer">Approval and edit history ({state.history.length})</summary>
          <ul className="mt-1 space-y-0.5">
            {state.history.map((h, i) => <li key={i}>{h.at.slice(0, 16).replace('T', ' ')} UTC · {h.action.replaceAll('_', ' ')}</li>)}
          </ul>
        </details>
      )}
    </div>
  )
}
