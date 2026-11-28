import { renderVersions, compareVersions, syncVersionComments, versionLabel } from './version-controls.mjs'

export function mountCaptions() {
  for (const card of document.querySelectorAll('[data-caption-channel][data-versions-url]')) {
    if (card.dataset.versionsReady) continue
    card.dataset.versionsReady = '1'
    const field = card.querySelector('[data-caption-field]')
    const list = card.querySelector('[data-version-list]')
    const status = card.querySelector('[data-save-status]')
    const notice = card.querySelector('[data-caption-notice]')
    const label = card.querySelector('[data-caption-version]')
    const back = card.querySelector('[data-caption-latest]')
    let state, selected = null, busy = false, destroyed = false, initialRead = true
    const notify = (text, tone = 'info') => window.jrcUI.message(notice, text, tone)
    async function api(id = null, comparison = null) {
      const query = new URLSearchParams()
      if (id) query.set('version', id)
      if (comparison) { query.set('compare_old', comparison.old); query.set('compare_new', comparison.new) }
      const url = card.dataset.versionsUrl + (query.size ? `?${query}` : '')
      const cached = initialRead && !query.size && window.jrcTabs?.readJSON(url)
      initialRead = false
      if (cached) return cached
      const response = await fetch(url, { credentials: 'same-origin', cache: 'no-store' })
      const result = await response.json().catch(() => ({}))
      if (!response.ok || response.redirected || !('can_edit' in result)) throw new Error(result.error || 'Could not load caption versions. Reload the tab.')
      return result
    }
    function controls() {
      field.readOnly = !state?.can_edit || !!selected || busy
      card.dataset.versionBusy = String(busy)
      back.hidden = !selected
      for (const control of list.querySelectorAll('button')) control.disabled = busy || control.dataset.unavailable === 'true'
    }
    function renderMeta() {
      if (destroyed) return
      syncVersionComments(card, state.versions)
      const shown = selected ? state.shown : state.versions.find(version => version.id === state.latest)
      card.dataset.commentVersion = shown?.id || ''
      card.dataset.commentRevision = shown?.revision || 0
      card.dataset.versionBusy = String(busy)
      label.textContent = shown ? `${versionLabel(shown)} · ${shown.id === state.latest ? 'Latest' : 'Older version, read only'} · ${shown.author}` : 'No saved version yet'
      renderVersions(list, { state, selected, open, act, compare: async version => {
        if (busy || (saver && !(await saver.flush()))) return
        if (version.latestAtMenu) version = state.versions.find(item => item.id === state.latest) || version
        await compareVersions(version, state, choice => api(null, choice))
      } })
      controls()
    }
    function show(next) {
      state = next
      if (!selected) {
        card.dataset.base = state.latest || ''
        card.dataset.revision = state.versions.find(version => version.id === state.latest)?.revision || 0
      }
      if (state.shown) field.value = state.shown.content.text
      field.defaultValue = field.value
      field.dispatchEvent(new Event('input', { bubbles: true }))
      renderMeta()
    }
    const saver = card.dataset.autosaveUrl ? window.jrcAutosave.create({
      root: card, status,
      async send() {
        const text = field.value
        const result = await window.jrcAutosave.postJSON(card.dataset.autosaveUrl, {
          text, base: card.dataset.base || null, revision: Number(card.dataset.revision || 0), device: window.jrcAutosave.deviceId(),
        }, card)
        field.defaultValue = text
        // Read the fresh snapshot after saving, but never replace text typed during that request.
        state = await api()
        card.dataset.base = result.version?.id || state.latest || ''
        card.dataset.revision = result.version?.revision || 0
        renderMeta()
        const messages = [result.notice]
        if (result.concurrent) messages.push(`${result.concurrent.author} saved V${result.concurrent.number} while you were editing. Your changes are kept as a separate version.`)
        if (messages.some(Boolean)) notify(messages.filter(Boolean).join(' '))
        const hint = card.querySelector('[data-reopens-review]')
        if (hint) { hint.textContent = result.hint || ''; hint.hidden = !result.hint }
        return { message: result.changed ? `Saved ${result.created ? 'as' : 'to'} V${result.version.number}` : 'No changes' }
      },
    }) : null
    const edited = event => { if (event.isTrusted && !selected && !busy && state?.can_edit) saver?.changed() }
    field.addEventListener('input', edited)
    field.addEventListener('blur', () => { if (saver?.dirty()) saver.flush() })
    async function open(id) {
      if (busy || destroyed || (saver && !(await saver.flush()))) return
      busy = true; controls()
      try { const next = await api(id); selected = id; show(next) }
      catch (err) { notify(err.message, 'error') }
      finally { busy = false; controls() }
    }
    async function act(version, action, extra = {}) {
      if (busy || destroyed) return
      if (action === 'trash' && !(await window.jrcUI.confirm(`Move ${versionLabel(version)} to Trash? You can restore it from the client's Trash.`))) return
      if (saver && !(await saver.flush())) { notify('Save your changes before changing versions.', 'error'); return }
      if (busy || destroyed) return
      if (version.latestAtMenu) version = state.versions.find(item => item.id === state.latest) || version
      busy = true; controls()
      try {
        const next = await window.jrcAutosave.postJSON(`${card.dataset.versionBase}versions/${version.id}/action/`, { action, device: window.jrcAutosave.deviceId(), ...extra }, card)
        selected = null; show(next)
        if (next.notice) notify(next.notice)
        if (action !== 'trash' && !next.notice) notify(action === 'rename' ? 'Name saved.' : 'New latest version created.', 'success')
        if (action === 'trash') {
          window.jrcUI.toast({ title: `${versionLabel(version)} moved to Trash`, tone: 'success', actions: next.undo ? [{ label: 'Undo', run: async () => {
            const restored = await window.jrcAutosave.postJSON(`${card.dataset.versionBase}versions/${version.id}/action/`, { action: 'restore', token: next.undo }, card)
            if (!destroyed && !busy && !selected && !saver?.dirty()) show(restored)
            window.jrcUI.toast({ title: 'Version restored from Trash', tone: 'success' })
            document.body.dispatchEvent(new CustomEvent('jrc:trash-changed', { bubbles: true, detail: { type: 'version' } }))
          } }] : [] })
          document.body.dispatchEvent(new CustomEvent('jrc:trash-changed', { bubbles: true, detail: { type: 'version' } }))
        }
      } catch (err) { notify(err.message, 'error') }
      finally { busy = false; controls() }
    }
    back.addEventListener('click', () => open(null))
    const unload = event => {
      if (!event.detail?.panel?.contains(card)) return
      destroyed = true; saver?.stop(); document.removeEventListener('jrc:panel-unload', unload)
    }
    document.addEventListener('jrc:panel-unload', unload)
    field.readOnly = true
    api().then(next => { if (!destroyed) show(next) }).catch(err => notify(err.message, 'error'))
  }
}
