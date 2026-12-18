import { create } from 'zustand'
import * as api from './api'

const kindOf = (file) => {
  const n = file.name.toLowerCase()
  if (n.endsWith('.pdf')) return 'pdf'
  if (n.endsWith('.zip')) return 'zip'
  return null
}

export const useStore = create((set, get) => ({
  staged: null, // file chosen on the upload page, not sent anywhere yet: { file, kind, url }
  docs: [], // drawings registered on the server: { id, name, info, status, symbols, reads }
  skipped: [],
  processing: false,
  phase: 'idle', // 'idle' | 'uploading' | 'reading'
  progress: { done: 0, total: 0 },
  error: null,
  selectedId: null,

  setError: (error) => set({ error }),
  select: (id) => set({ selectedId: id }),

  async refresh(id) {
    const data = await api.getRecords(id)
    set((s) => ({ docs: s.docs.map((d) => (d.id === id ? { ...d, data } : d)) }))
  },

  async review(id, itemId, action, fields) {
    await api.reviewItem(id, itemId, action, fields)
    await get().refresh(id)
  },

  async retry(id) {
    const patch = (fields) => set((s) => ({ docs: s.docs.map((d) => (d.id === id ? { ...d, ...fields } : d)) }))
    patch({ status: 'processing', message: null })
    try {
      await api.processDocument(id)
      patch({ status: 'done', data: await api.getRecords(id) })
    } catch (e) {
      patch({ status: get().docs.find((d) => d.id === id)?.data ? 'done' : 'error', message: e.message })
      throw e
    }
  },

  async verify(id) {
    const res = await api.verifyDocument(id)
    await get().refresh(id)
    return res
  },

  async discardResults() {
    const old = get().docs
    set({ docs: [], skipped: [], selectedId: null })
    await Promise.allSettled(old.map((d) => api.deleteDocument(d.id)))
  },

  stage(file) {
    const kind = kindOf(file)
    if (!kind) {
      set({ error: 'Please choose a PDF or a ZIP file.' })
      return
    }
    const prev = get().staged
    if (prev?.url) URL.revokeObjectURL(prev.url)
    set({
      staged: { file, kind, url: kind === 'pdf' ? URL.createObjectURL(file) : null },
      error: null,
    })
    get().discardResults()
  },

  unstage() {
    const prev = get().staged
    if (prev?.url) URL.revokeObjectURL(prev.url)
    set({ staged: null, error: null })
  },

  async process() {
    const { staged, processing } = get()
    if (!staged || processing) return false
    set({ processing: true, phase: 'uploading', error: null, docs: [], skipped: [], progress: { done: 0, total: 0 } })
    const patch = (id, fields) =>
      set((s) => ({ docs: s.docs.map((d) => (d.id === id ? { ...d, ...fields } : d)) }))

    let docs
    try {
      if (staged.kind === 'pdf') {
        // A multi-page PDF comes back as one drawing per page, so no page is silently ignored.
        const res = await api.uploadPdf(staged.file)
        docs = res.documents ?? [res]
        if (res.skipped?.length) set({ skipped: res.skipped })
      } else {
        const res = await api.uploadZip(staged.file)
        docs = res.documents
        set({ skipped: res.skipped })
      }
    } catch (e) {
      set({ processing: false, phase: 'idle', error: e.message })
      return false
    }

    docs = docs.map((d) => ({ ...d, status: 'uploaded' }))
    set({ docs, selectedId: docs[0]?.id ?? null, phase: 'reading', progress: { done: 0, total: docs.length } })

    let okCount = 0
    let attempted = 0
    for (const d of docs) {
      // A notes or schedule page from a multi-page PDF is not run through full extraction automatically
      // (it would spend a full sheet's budget). The engineer can process it from the results page.
      if (d.page_type === 'reference' && d.page_count > 1) {
        patch(d.id, { status: 'skipped' })
        set((s) => ({ progress: { ...s.progress, done: s.progress.done + 1 } }))
        continue
      }
      attempted += 1
      patch(d.id, { status: 'processing' })
      try {
        // A legend or symbol sheet in a batch is read for conventions, not run through P&ID extraction.
        // A filename is only a hint, so the content decides: a file that really holds a legend is read for
        // conventions; anything else goes through normal extraction.
        let isLegend = false
        if (d.role_hint === 'legend_candidate') {
          const found = await api.discoverLegend(d.id)
          isLegend = found.mode === 'documented'
        }
        if (!isLegend) await api.processDocument(d.id)
        const data = await api.getRecords(d.id)
        patch(d.id, { status: 'done', data })
        okCount += 1
      } catch (e) {
        patch(d.id, { status: 'error', message: e.message })
      }
      set((s) => ({ progress: { ...s.progress, done: s.progress.done + 1 } }))
    }
    set({ processing: false, phase: 'idle' })
    if (attempted > 0 && okCount === 0) set({ error: 'Processing failed for every drawing. Check the backend log.' })
    else {
      const prev = get().staged
      if (prev?.url) URL.revokeObjectURL(prev.url)
      set({ staged: null })
    }
    return okCount > 0
  },
}))
