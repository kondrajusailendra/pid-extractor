import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Loader2, ScanLine } from 'lucide-react'
import { getSpend } from '../api'
import { APP_NAME } from '../profile'
import { useStore } from '../store'

export default function Navbar() {
  const processing = useStore((s) => s.processing)
  const progress = useStore((s) => s.progress)
  const hasResults = useStore((s) => s.docs.some((d) => d.status === 'done'))

  const [spend, setSpend] = useState(null)
  useEffect(() => {
    let alive = true
    getSpend().then((s) => alive && setSpend(s)).catch(() => {})
    return () => { alive = false }
  }, [processing])

  const lock = (e) => {
    if (processing) e.preventDefault()
  }

  return (
    <header className="h-14 shrink-0 border-b border-blue-100 bg-white">
      <div className="mx-auto flex h-full max-w-[1600px] items-center justify-between px-5">
        <Link
          to="/upload"
          onClick={lock}
          aria-disabled={processing}
          title={processing ? 'Processing in progress. Please wait.' : 'Back to upload'}
          className={`flex items-center gap-2 text-lg font-semibold ${
            processing ? 'cursor-not-allowed text-slate-400' : 'text-blue-700 hover:text-blue-800'
          }`}
        >
          <span className="grid h-8 w-8 place-items-center rounded-lg bg-blue-600 text-white">
            <ScanLine size={18} />
          </span>
          {APP_NAME}
        </Link>

        <div className="flex items-center gap-4 text-sm">
          
          {processing && (
            <span className="flex items-center gap-2 rounded-full bg-blue-50 px-3 py-1 text-blue-700">
              <Loader2 size={14} className="animate-spin" />
              {progress.total ? `Processing ${Math.min(progress.done + 1, progress.total)} of ${progress.total}` : 'Uploading…'}
            </span>
          )}
          
        </div>
      </div>
    </header>
  )
}
