async function handle(res) {
  if (!res.ok) {
    let msg = res.statusText
    try {
      const body = await res.json()
      msg = body.detail || msg
    } catch {
      /* non-JSON error body */
    }
    throw new Error(msg || 'Request failed')
  }
  return res.json()
}

function postFile(path, file) {
  const form = new FormData()
  form.append('file', file)
  return fetch(path, { method: 'POST', body: form }).then(handle)
}

const send = (method, path, body) =>
  fetch(path, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  }).then(handle)

export const uploadPdf = (file) => postFile('/api/documents', file)
export const uploadZip = (file) => postFile('/api/documents/zip', file)
export const getRecords = (id) => send('GET', `/api/documents/${id}/records`)
export const deleteDocument = (id) => send('DELETE', `/api/documents/${id}`)
export const processDocument = (id) => send('POST', `/api/documents/${id}/process`)
export const reviewItem = (id, itemId, action, fields) =>
  send('PATCH', `/api/documents/${id}/review/${itemId}`, { action, fields })
export const verifyDocument = (id) => send('POST', `/api/documents/${id}/verify`)
export const askDocument = (id, question) => send('POST', `/api/documents/${id}/ask`, { question })
export const imageUrl = (id, dpi = 100) => `/api/documents/${id}/image?dpi=${dpi}`
export const getSpend = () => send('GET', '/api/spend')
export const addItem = (id, kind, fields, bbox) => send('POST', `/api/documents/${id}/items`, { kind, fields, bbox })
export const answerKeyUrl = (id) => `/api/documents/${id}/answer-key`
export const exportUrl = (ids) => `/api/export.xlsx?ids=${ids.join(',')}`
export const cropUrl = (id, bbox, pad = 24, dpi = 220) =>
  `/api/documents/${id}/crop?x0=${bbox[0]}&y0=${bbox[1]}&x1=${bbox[2]}&y1=${bbox[3]}&pad=${pad}&dpi=${dpi}`
export const getLegend = (id) => send('GET', `/api/documents/${id}/legend`)
export const discoverLegend = (id) => send('POST', `/api/documents/${id}/legend/discover`)
export const legendEntry = (id, entryId, action, fields) => send('PATCH', `/api/documents/${id}/legend/entries/${entryId}`, { action, fields })
export const addLegendEntry = (id, body) => send('POST', `/api/documents/${id}/legend/entries`, body)
export const approveLegend = (id, approved) => send('POST', `/api/documents/${id}/legend/approve`, { approved })
export const cloneLegend = (id) => send('POST', `/api/documents/${id}/legend/clone`)
export const linkLegend = (id, sourceId) => send('POST', `/api/documents/${id}/legend/link`, { source_id: sourceId })
export const unlinkLegend = (id, sourceId) => send('DELETE', `/api/documents/${id}/legend/link/${sourceId}`)
