import { useNavigate } from 'react-router-dom'
import { ArrowRight, Mail, Phone, ScanLine } from 'lucide-react'
import { APP_NAME, PROFILE } from '../profile'

export default function Welcome() {
  const nav = useNavigate()
  const initials = PROFILE.name
    .split(' ')
    .map((p) => p[0])
    .slice(0, 2)
    .join('')
    .toUpperCase()

  return (
    <main className="grid min-h-full place-items-center bg-gradient-to-b from-blue-50 via-white to-white p-6">
      <section className="w-full max-w-md rounded-2xl border border-blue-100 bg-white p-8 shadow-xl shadow-blue-100/60">
        <div className="mb-6 flex items-center gap-2 text-blue-700">
          <span className="grid h-8 w-8 place-items-center rounded-lg bg-blue-600 text-white">
            <ScanLine size={18} />
          </span>
          <span className="font-semibold">{APP_NAME}</span>
        </div>

        <div className="flex items-center gap-4">
          <div className="grid h-16 w-16 shrink-0 place-items-center rounded-full bg-blue-600 text-xl font-semibold text-white">
            {initials}
          </div>
          <div>
            <h1 className="text-xl font-semibold text-slate-900">{PROFILE.name}</h1>
            <p className="text-sm text-slate-500">{PROFILE.role}</p>
          </div>
        </div>

        <dl className="mt-6 space-y-3 text-sm">
          <div className="flex items-center gap-3 rounded-lg bg-blue-50/70 px-4 py-3">
            <Mail size={16} className="text-blue-600" />
            <dd className="text-slate-700">{PROFILE.email}</dd>
          </div>
          <div className="flex items-center gap-3 rounded-lg bg-blue-50/70 px-4 py-3">
            <Phone size={16} className="text-blue-600" />
            <dd className="text-slate-700">{PROFILE.phone}</dd>
          </div>
        </dl>

        <button
          onClick={() => nav('/upload')}
          className="mt-8 flex w-full items-center justify-center gap-2 rounded-xl bg-blue-600 px-5 py-3 font-medium text-white transition hover:bg-blue-700"
        >
          Continue to application <ArrowRight size={18} />
        </button>
      </section>
    </main>
  )
}
