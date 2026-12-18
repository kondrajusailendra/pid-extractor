import { useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { AlertCircle, FileArchive, FileText, FileUp, Play, X } from 'lucide-react'
import { useStore } from '../store'

const formatSize = (bytes) =>
  bytes > 1024 * 1024 ? `${(bytes / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`

export default function Upload() {
  const staged = useStore((s) => s.staged)
  const error = useStore((s) => s.error)
  const { stage, unstage } = useStore.getState()
  const nav = useNavigate()
  const input = useRef(null)
  const [drag, setDrag] = useState(false)

  const pick = (file) => file && stage(file)

  const dropzone = (compact) => (
    <div
      onDragOver={(e) => { e.preventDefault(); setDrag(true) }}
      onDragLeave={() => setDrag(false)}
      onDrop={(e) => { e.preventDefault(); setDrag(false); pick(e.dataTransfer.files[0]) }}
      onClick={() => input.current.click()}
      className={`grid cursor-pointer place-items-center rounded-2xl border-2 border-dashed px-6 text-center transition ${
        compact ? 'py-10' : 'mt-6 py-20'
      } ${drag ? 'border-blue-500 bg-blue-50' : 'border-blue-200 bg-blue-50/40 hover:bg-blue-50'}`}
    >
      <div className="flex flex-col items-center gap-3">
        <span className="grid h-14 w-14 place-items-center rounded-full bg-blue-600 text-white"><FileUp size={26} /></span>
        <p className="font-medium">{compact ? 'Drop another PDF or ZIP, or click to replace' : 'Drop a PDF or a ZIP of PDFs here, or click to browse'}</p>
        {!compact && <p className="text-sm text-slate-500">One drawing, or a ZIP to process several as a batch</p>}
      </div>
    </div>
  )

  return (
    <main className="mx-auto h-full max-w-[1400px] overflow-y-auto p-6">
      <input
        ref={input}
        type="file"
        accept=".pdf,.zip,application/pdf,application/zip,application/x-zip-compressed"
        hidden
        onChange={(e) => {
          pick(e.target.files[0])
          e.target.value = ''
        }}
      />

      {error && (
        <div className="mx-auto mb-4 flex max-w-3xl items-start gap-2 rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
          <AlertCircle size={16} className="mt-0.5 shrink-0" /> {error}
        </div>
      )}

      {!staged ? (
        <section className="mx-auto max-w-3xl">
          <h1 className="text-2xl font-semibold">Upload a P&ID</h1>
          <p className="mt-1 text-slate-500">Upload a drawing to extract the instrument list and see where each item sits on the sheet.</p>

          {dropzone(false)}
        </section>
      ) : (
        <section>
          <div className="grid gap-6 lg:grid-cols-[340px_1fr]">
            <div>
              {dropzone(true)}
              <p className="mt-3 flex items-center gap-2 text-sm text-slate-600">
                {staged.kind === 'pdf' ? <FileText size={14} className="shrink-0 text-blue-600" /> : <FileArchive size={14} className="shrink-0 text-blue-600" />}
                <span className="truncate" title={staged.file.name}>{staged.file.name}</span>
                <span className="shrink-0 text-slate-400">· {formatSize(staged.file.size)}</span>
              </p>
            </div>

            <div className="relative">
              <button
                onClick={unstage}
                title="Remove and start over"
                aria-label="Remove selected file"
                className="absolute left-3 top-3 z-30 grid h-8 w-8 place-items-center rounded-full bg-white/95 text-slate-600 shadow ring-1 ring-blue-100 transition hover:bg-red-50 hover:text-red-600"
              >
                <X size={16} />
              </button>
              {staged.kind === 'pdf' ? (
                <iframe
                  title={staged.file.name}
                  src={`${staged.url}#toolbar=0&navpanes=0`}
                  className="block w-full rounded-xl border border-blue-100 bg-slate-50"
                  style={{ height: 'calc(100vh - 240px)' }}
                />
              ) : (
                <div
                  className="grid place-items-center rounded-xl border border-dashed border-blue-200 bg-blue-50/40 text-center text-slate-500"
                  style={{ height: 'calc(100vh - 240px)' }}
                >
                  <div>
                    <FileArchive size={40} className="mx-auto mb-2 text-blue-400" />
                    Batch upload: drawings are shown after processing.
                  </div>
                </div>
              )}
            </div>
          </div>

          <div className="mt-6 flex justify-center pb-4">
            <button
              onClick={() => nav('/results')}
              className="flex items-center justify-center gap-2 rounded-xl bg-blue-600 px-10 py-3 font-medium text-white shadow-lg shadow-blue-200 transition hover:bg-blue-700"
            >
              <Play size={18} /> Process {staged.kind === 'zip' ? 'drawings' : 'drawing'}
            </button>
          </div>
        </section>
      )}
    </main>
  )
}
