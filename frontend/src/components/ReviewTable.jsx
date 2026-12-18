import { useState } from 'react'
import { Check, Crosshair, Loader2, Pencil, RotateCcw, Save, X } from 'lucide-react'

import { STATUS } from '../status'

const Skeleton = ({ cols, rows = 8 }) =>
  Array.from({ length: rows }, (_, i) => (
    <tr key={i}>
      {Array.from({ length: cols }, (_, j) => (
        <td key={j} className="px-4 py-3">
          <div className="h-4 animate-pulse rounded bg-blue-100/80" style={{ width: `${40 + ((i + j) % 4) * 18}px`, maxWidth: '100%' }} />
        </td>
      ))}
    </tr>
  ))

const btn = 'inline-flex items-center gap-1 rounded px-1.5 py-1 text-xs font-medium disabled:opacity-50'

/**
 * columns: [{ key, label, editable?, render? }]
 * rows: records with id, status, issues, review
 * draft: when set, a new row is shown at the top of the table for the engineer to fill in, in the same columns:
 *   { values, busy, error, placing, placed, onChange(key, value), onPlace(), onSave(), onCancel() }
 */
export default function ReviewTable({ columns, rows, loading, selectedId, onSelect, onReview, empty, stickyTop = 0, draft = null }) {
  const [editing, setEditing] = useState(null) // { id, values }
  const [busy, setBusy] = useState(null)
  const headCls = 'sticky z-20 bg-blue-50 px-4 py-2.5 shadow-[0_1px_0_0_#dbeafe]'
  const headStyle = { top: stickyTop }

  const act = async (id, action, fields) => {
    setBusy(id)
    try {
      await onReview(id, action, fields)
    } finally {
      setBusy(null)
    }
  }

  const startEdit = (r) => {
    const values = {}
    columns.filter((c) => c.editable).forEach((c) => { values[c.key] = r[c.key] ?? '' })
    setEditing({ id: r.id, values })
  }

  const save = async () => {
    const { id, values } = editing
    setEditing(null)
    await act(id, 'edit', values)
  }

  const firstEditable = columns.find((c) => c.editable)?.key

  return (
    <div className="overflow-x-clip rounded-xl border border-blue-100">
      <table className="w-full text-left text-sm">
        <thead className="text-xs uppercase tracking-wide text-slate-600">
          <tr>
            {columns.map((c) => <th key={c.key} className={headCls} style={headStyle}>{c.label}</th>)}
            <th className={headCls} style={headStyle}>Status</th>
            <th className={headCls} style={headStyle}>Issues</th>
            <th className={`${headCls} text-right`} style={headStyle}>Review</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-blue-50">
          {draft && !loading && (
            <tr className="bg-blue-50/70 align-top">
              {columns.map((c) => (
                <td key={c.key} className="px-4 py-2">
                  {c.editable ? (
                    <input
                      autoFocus={c.key === firstEditable}
                      value={draft.values[c.key] ?? ''}
                      placeholder={c.label}
                      onChange={(e) => draft.onChange(c.key, e.target.value)}
                      onKeyDown={(e) => { if (e.key === 'Enter') draft.onSave(); if (e.key === 'Escape') draft.onCancel() }}
                      className="w-full min-w-[80px] rounded border border-blue-300 bg-white px-2 py-1 text-sm outline-none focus:ring-2 focus:ring-blue-200"
                    />
                  ) : c.key === 'id' ? (
                    <span className="text-xs font-medium text-blue-700">New</span>
                  ) : (
                    <span className="text-slate-300">—</span>
                  )}
                </td>
              ))}
              <td className="px-4 py-2">
                <span className="whitespace-nowrap rounded-full bg-blue-100 px-2 py-0.5 text-xs font-medium text-blue-700">New row</span>
              </td>
              <td className="max-w-xs px-4 py-2 text-xs">
                {draft.error ? (
                  <span className="text-red-600">{draft.error}</span>
                ) : draft.placed ? (
                  <span className="text-green-700">Location set on the drawing.</span>
                ) : (
                  <span className="text-slate-500">Fill in the values, then place it on the drawing so it can be checked.</span>
                )}
              </td>
              <td className="whitespace-nowrap px-4 py-2 text-right">
                <button onClick={draft.placing ? draft.onCancelPlace : draft.onPlace} className={`${btn} ${draft.placing ? 'bg-blue-600 text-white' : 'text-blue-700 hover:bg-blue-100'}`}>
                  <Crosshair size={13} /> {draft.placing ? 'Click the drawing…' : draft.placed ? 'Move' : 'Place'}
                </button>
                <button onClick={draft.onSave} disabled={draft.busy} className={`${btn} text-blue-700 hover:bg-blue-100`}>
                  {draft.busy ? <Loader2 size={13} className="animate-spin" /> : <Save size={13} />} Save
                </button>
                <button onClick={draft.onCancel} className={`${btn} text-slate-500 hover:bg-slate-100`}><X size={13} /> Cancel</button>
              </td>
            </tr>
          )}
          {loading ? (
            <Skeleton cols={columns.length + 3} />
          ) : (
            rows.map((r) => {
              const isEditing = editing?.id === r.id
              const st = STATUS[r.status] ?? STATUS.review
              const manualDefault = r.source === 'manual' && r.review === 'accepted' // an added row is accepted until changed
              return (
                <tr
                  key={r.id}
                  onClick={() => onSelect?.(r.id)}
                  className={`cursor-pointer align-top transition ${r.id === selectedId ? 'bg-blue-100/70' : 'hover:bg-blue-50/60'} ${
                    r.status === 'rejected' ? 'opacity-50' : ''
                  }`}
                >
                  {columns.map((c) => (
                    <td key={c.key} className="px-4 py-2">
                      {isEditing && c.editable ? (
                        <input
                          value={editing.values[c.key]}
                          onClick={(e) => e.stopPropagation()}
                          onChange={(e) => setEditing({ ...editing, values: { ...editing.values, [c.key]: e.target.value } })}
                          onKeyDown={(e) => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setEditing(null) }}
                          className="w-full min-w-[80px] rounded border border-blue-300 px-2 py-1 text-sm outline-none focus:ring-2 focus:ring-blue-200"
                        />
                      ) : c.render ? (
                        c.render(r)
                      ) : (
                        <span className={c.key === 'id' ? 'text-slate-500' : c.key === 'tag' || c.key === 'number' ? 'font-medium' : ''}>
                          {r[c.key] ?? <span className="text-slate-400">—</span>}
                        </span>
                      )}
                    </td>
                  ))}
                  <td className="px-4 py-2">
                    <span className={`whitespace-nowrap rounded-full px-2 py-0.5 text-xs font-medium ${st.cls}`}>{r.source === 'manual' && r.status === 'accepted' ? 'Added by you' : st.label}</span>
                  </td>
                  <td className="max-w-xs px-4 py-2 text-xs text-slate-500">
                    {r.issues?.length ? r.issues.map((i) => i.message).join('; ') : ''}
                  </td>
                  <td className="whitespace-nowrap px-4 py-2 text-right" onClick={(e) => e.stopPropagation()}>
                    {isEditing ? (
                      <>
                        <button onClick={save} className={`${btn} text-blue-700 hover:bg-blue-100`}><Save size={13} /> Save</button>
                        <button onClick={() => setEditing(null)} className={`${btn} text-slate-500 hover:bg-slate-100`}><X size={13} /> Cancel</button>
                      </>
                    ) : (
                      <>
                        {r.review !== 'accepted' && r.review !== 'edited' && r.review !== 'rejected' && (
                          <button disabled={busy === r.id} onClick={() => act(r.id, 'accept')} className={`${btn} text-green-700 hover:bg-green-50`}><Check size={13} /> Accept</button>
                        )}
                        {r.review !== 'rejected' && (
                          <button disabled={busy === r.id} onClick={() => startEdit(r)} className={`${btn} text-blue-700 hover:bg-blue-50`}><Pencil size={13} /> Edit</button>
                        )}
                        {r.review !== 'rejected' && (
                          <button disabled={busy === r.id} onClick={() => act(r.id, 'reject')} className={`${btn} text-red-600 hover:bg-red-50`}><X size={13} /> Reject</button>
                        )}
                        {r.review && !manualDefault && (
                          <button disabled={busy === r.id} onClick={() => act(r.id, 'reset')} title="Undo: go back to the extracted value" className={`${btn} text-slate-500 hover:bg-slate-100`}><RotateCcw size={13} /> Undo</button>
                        )}
                      </>
                    )}
                  </td>
                </tr>
              )
            })
          )}
          {!loading && !rows.length && !draft && (
            <tr>
              <td colSpan={columns.length + 3} className="px-4 py-10 text-center text-slate-500">{empty}</td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}
