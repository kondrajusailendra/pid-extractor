import { useEffect } from 'react'
import { Outlet, Route, Routes } from 'react-router-dom'
import Navbar from './components/Navbar'
import Results from './pages/Results'
import Upload from './pages/Upload'
import Welcome from './pages/Welcome'
import { useStore } from './store'

function Shell() {
  const processing = useStore((s) => s.processing)

  // Warn before closing or refreshing the tab while a run is in progress.
  useEffect(() => {
    if (!processing) return
    const warn = (e) => {
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [processing])

  return (
    <div className="flex h-full flex-col">
      <Navbar />
      <div className="min-h-0 flex-1">
        <Outlet />
      </div>
    </div>
  )
}

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<Welcome />} />
      <Route element={<Shell />}>
        <Route path="/upload" element={<Upload />} />
        <Route path="/results" element={<Results />} />
      </Route>
    </Routes>
  )
}
