import { Editor } from '@tiptap/core'
import { Placeholder } from '@tiptap/extensions'
import { editorExtensions } from './extensions.mjs'
import { renderVersions as versionTiles, compareVersions, syncVersionComments, versionLabel, versionDate as date } from './version-controls.mjs'
import { mountCaptions } from './captions.mjs'

// Script and Concept tabs (P1-B08). P2-B08: the text is edited right in place and saves automatically
// (window.jrcAutosave, jrc_production/autosave.js); the server applies the version rule: the first edit
// starts a version, the same person on the same device keeps writing into it for 15 minutes after the
// last edit, otherwise a new version starts. This module runs once per page and mounts the editor
// whenever the tab's panel appears (the detail switches tabs without a page load).

const empty = { type: 'doc', content: [{ type: 'paragraph' }] }

function mount(panel) {
  const noun = panel.dataset.noun || 'script'
  const Noun = noun.charAt(0).toUpperCase() + noun.slice(1)
  const $ = name => panel.querySelector(`#script-${name}`)
  const autosave = window.jrcAutosave
  const device = autosave.deviceId()
  let state = null, selected = null, comparisonChoice = null, busy = false, destroyed = false
  // The saved version this editor writes on top of (null before the first one) and its revision.
  let base = null, revision = 0, initialRead = true

  const editable = () => !!state?.can_edit && !selected && !busy && !destroyed
  const sections = panel.querySelector('#script-sections')
  // Created before the editor: TipTap may report its first transaction while being constructed.
  const saver = autosave.create({
    root: panel,
    status: $('status'),
    async send() {
      const result = await autosave.postJSON(panel.dataset.url, {
        action: 'autosave', base, revision, device, content: editor.getJSON(),
      }, panel)
      const saved = result.saved || {}
      if (saved.version) { base = saved.version.id; revision = saved.version.revision }
      state = result
      renderMeta()
      if (saved.concurrent) {
        notice(`${saved.concurrent.author} saved V${saved.concurrent.number} while you were editing. Your text is kept as its own version; compare the versions to combine them.`)
      }
      if (!saved.changed) return { message: 'No changes' }
      return { message: saved.created ? `Saved as V${saved.version.number}` : `Saved to V${saved.version.number}` }
    },
  })
  const editor = new Editor({
    element: $('editor'),
    extensions: [...editorExtensions(), Placeholder.configure({ placeholder: panel.dataset.empty || `Write the ${noun}…` })],
    content: empty,
    editable: false,
    editorProps: { attributes: { role: 'textbox', 'aria-label': `${Noun} text`, 'aria-multiline': 'true' } },
    onUpdate() { if (editable()) saver.changed() },
    onTransaction({ editor: current }) {
      for (const button of $('toolbar').querySelectorAll('[data-command]')) {
        const command = button.dataset.command
        if (command === 'undo' || command === 'redo') continue
        button.setAttribute('aria-pressed', String(command === 'h2'
          ? current.isActive('heading', { level: 2 }) : current.isActive(command)))
      }
      for (const [type, mark] of [['text', 'textColor'], ['highlight', 'highlightColor']]) {
        const trigger = $('toolbar').querySelector(`[data-palette="${type}"]`)
        const color = current.getAttributes(mark).color
        if (trigger) trigger.style.setProperty('--chosen-color', color || (type === 'text' ? '#292524' : 'transparent'))
        for (const choice of $('toolbar').querySelectorAll(`[data-color-kind="${type}"]`)) {
          choice.setAttribute('aria-pressed', String(color === choice.dataset.color || (!color && !choice.dataset.color)))
        }
      }
      renderSections(current)
    },
  })

  // P2-B14: content with several formats keeps one script with a section (a heading) per format.
  // "+ Short form" adds the heading at the end; a format whose heading is already there is marked done.
  // ``current`` comes from TipTap's transaction while the editor is still being constructed.
  function renderSections(current) {
    if (!sections || !current) return
    sections.hidden = !editable()
    const headings = new Set()
    current.state.doc.descendants(node => {
      if (node.type.name === 'heading') headings.add(node.textContent.trim().toLowerCase())
    })
    for (const button of sections.querySelectorAll('[data-script-section]')) {
      const label = button.dataset.scriptSection
      const present = headings.has(label.toLowerCase())
      button.disabled = present
      button.textContent = `${present ? '✓' : '+'} ${label}`
      button.setAttribute('aria-label', present ? `${label} section is in the script` : `Add a ${label} section at the end`)
    }
  }

  function message(text, tone = 'info') {
    window.jrcUI.toast({ title: text, tone })
  }
  function notice(text) {
    $('lock').textContent = text || ''
    $('lock').hidden = !text
  }

  async function api(version = null, comparison = comparisonChoice) {
    const query = new URLSearchParams()
    if (version) query.set('version', version)
    if (comparison?.old) query.set('compare_old', comparison.old)
    if (comparison?.new) query.set('compare_new', comparison.new)
    const suffix = query.size ? `?${query}` : ''
    const cached = initialRead && !suffix && window.jrcTabs?.readJSON(panel.dataset.url)
    initialRead = false
    if (cached) return cached
    let response
    try {
      response = await fetch(panel.dataset.url + suffix, { credentials: 'same-origin', cache: 'no-store' })
    } catch {
      throw new Error(`Connection lost. The ${noun} could not be loaded.`)
    }
    const result = await response.json().catch(() => ({}))
    if (!response.ok || response.redirected || !('can_edit' in result)) {
      throw new Error(result.error || (response.status === 403 || response.redirected
        ? 'Your access changed. Reload the page and sign in.'
        : `The ${noun} could not be loaded. Please retry.`))
    }
    return result
  }

  // P2-B50: custom text colors of the workspace in their slots (the same for everyone; stored on the server).
  const SLOTS = 6
  function renderCustomColors() {
    const holder = $('toolbar').querySelector('[data-custom-slots]')
    if (!holder) return
    const colors = state?.custom_colors || []
    holder.replaceChildren(...Array.from({ length: SLOTS }, (_, index) => {
      const button = document.createElement('button')
      button.type = 'button'
      button.className = 'script-swatch'
      button.dataset.customSlot = String(index + 1)
      if (colors[index]) {
        Object.assign(button.dataset, { colorKind: 'text', color: colors[index] })
        button.setAttribute('aria-label', `Custom color ${index + 1}: ${colors[index]}`)
        button.style.setProperty('--swatch', colors[index])
        button.setAttribute('aria-pressed', String(editor.getAttributes('textColor').color === colors[index]))
      } else {
        button.disabled = true
        button.classList.add('script-swatch-empty')
        button.setAttribute('aria-label', `Custom color slot ${index + 1}, empty`)
      }
      return button
    }))
  }

  function controls() {
    const on = editable()
    if (editor.isEditable !== on) editor.setEditable(on, false)
    $('toolbar').hidden = !on
    renderSections(editor)
    $('latest').hidden = !selected
    $('reload').disabled = busy
    for (const control of $('versions').querySelectorAll('button, input')) control.disabled = busy || control.dataset.unavailable === 'true'
  }

  // Version line, saved versions and comparison; never touches the text being typed.
  function renderMeta() {
    syncVersionComments(panel.closest('[data-tab]') || panel, state.versions)
    const shown = selected ? state.shown : state.versions.find(version => version.id === state.latest)
    panel.dataset.commentVersion = shown?.id || ''
    panel.dataset.commentRevision = String(shown?.revision || 0)
    $('version').textContent = shown
      ? `${versionLabel(shown)} · ${shown.id === state.latest ? 'Latest' : 'Older version, read only'} · ${date(shown.saved_at)} · ${shown.author}`
      : (state.can_edit ? `No ${noun} yet. Start typing below; it saves automatically.` : (panel.dataset.empty || `No ${noun} yet.`))
    renderVersions()
    renderCustomColors()
    controls()
  }

  function renderVersions() {
    versionTiles($('versions'), { state, selected, open: openVersion, act: actVersion, compare: async version => {
      if (busy || !(await saver.flush())) return
      if (version.latestAtMenu) version = state.versions.find(item => item.id === state.latest) || version
      await compareVersions(version, state, choice => api(null, choice))
    } })
  }

  async function actVersion(version, action, extra = {}) {
    if (busy || destroyed) return
    if (action === 'trash' && !(await window.jrcUI.confirm(`Move ${versionLabel(version)} to Trash? You can restore it from the client's Trash.`))) return
    if (!(await saver.flush())) { message('Save your changes before changing versions.', 'error'); return }
    if (busy || destroyed) return
    if (version.latestAtMenu) version = state.versions.find(item => item.id === state.latest) || version
    busy = true; controls()
    try {
      const prefix = panel.querySelector('[data-version-name-base]').dataset.versionNameBase
      const result = await autosave.postJSON(`${prefix}versions/${version.id}/action/`, { action, device: window.jrcAutosave.deviceId(), ...extra }, panel)
      selected = null
      showText(result)
      if (action === 'trash') {
        window.jrcUI.toast({ title: `${versionLabel(version)} moved to Trash`, tone: 'success', actions: result.undo ? [{ label: 'Undo', run: async () => {
          const restored = await autosave.postJSON(`${prefix}versions/${version.id}/action/`, { action: 'restore', token: result.undo }, panel)
          if (!destroyed && !busy && !selected && !saver.dirty()) showText(restored)
          window.jrcUI.toast({ title: 'Version restored from Trash', tone: 'success' })
          document.body.dispatchEvent(new CustomEvent('jrc:trash-changed', { bubbles: true, detail: { type: 'version' } }))
        } }] : [] })
        document.body.dispatchEvent(new CustomEvent('jrc:trash-changed', { bubbles: true, detail: { type: 'version' } }))
      } else message(action === 'rename' ? 'Name saved.' : 'New latest version created.', 'success')
    } catch (error) { message(error.message, 'error') }
    finally { busy = false; controls() }
  }

  // Show the latest version as the editable text (or the chosen older one, read only).
  function showText(next) {
    state = next
    const latest = state.versions.find(version => version.id === state.latest)
    base = latest ? latest.id : null
    revision = latest ? latest.revision : 0
    editor.commands.setContent(state.shown?.content || empty, { emitUpdate: false })
    $('editor').setAttribute('aria-busy', 'false')
    $('message').textContent = selected ? 'Reading an older saved version. Choose “Back to latest” to keep editing.'
      : (state.can_edit ? 'Click in the text to edit. Changes save automatically.' : 'Read only. You can browse saved versions.')
    renderMeta()
  }

  async function openVersion(id) {
    if (busy || destroyed) return
    if (saver.dirty() && !(await saver.flush())) { message('Your latest changes are not saved yet. Try again when they are.', 'error'); return }
    busy = true; controls()
    try {
      const next = await api(id)
      selected = id
      showText(next)
    } catch (error) { message(error.message, 'error') }
    finally { busy = false; controls() }
  }

  const listeners = []
  const on = (element, type, handler) => { element.addEventListener(type, handler); listeners.push([element, type, handler]) }
  on($('copy'), 'click', () => window.jrcCopyText(editor.getText({ blockSeparator: '\n' }), $('copy')))
  on($('latest'), 'click', () => openVersion(null))
  on($('reload'), 'click', async () => {
    if (busy) return
    if (saver.dirty() && !(await saver.flush()) && !(await window.jrcUI.confirm('Reload and lose changes that have not reached the server? Copy your text first if needed.'))) return
    busy = true; controls()
    try {
      selected = null
      comparisonChoice = null
      showText(await api())
      notice('')
      message(`${Noun} reloaded.`, 'success')
    } catch (error) { message(error.message, 'error') }
    finally { busy = false; controls() }
  })
  const commands = {
    paragraph: chain => chain.setParagraph(), h2: chain => chain.toggleHeading({ level: 2 }),
    bold: chain => chain.toggleBold(), italic: chain => chain.toggleItalic(),
    bulletList: chain => chain.toggleBulletList(), orderedList: chain => chain.toggleOrderedList(),
    taskList: chain => chain.toggleTaskList(), undo: chain => chain.undo(), redo: chain => chain.redo(),
  }
  on($('toolbar'), 'mousedown', event => {
    if (event.target.closest('button')) event.preventDefault()
  })
  on($('toolbar'), 'click', event => {
    const button = event.target.closest('[data-command]')
    if (button && editable()) commands[button.dataset.command](editor.chain().focus()).run()
    const trigger = event.target.closest('[data-palette]')
    if (trigger && editable()) {
      const palette = $('toolbar').querySelector(`[data-palette-content="${trigger.dataset.palette}"]`)
      const opening = palette.hidden
      for (const other of $('toolbar').querySelectorAll('[data-palette-content]')) other.hidden = true
      for (const other of $('toolbar').querySelectorAll('[data-palette]')) other.setAttribute('aria-expanded', 'false')
      palette.hidden = !opening; trigger.setAttribute('aria-expanded', String(opening))
      if (opening) {
        const rect = trigger.getBoundingClientRect()
        palette.style.position = 'fixed'
        palette.style.left = `${Math.max(8, Math.min(rect.left, innerWidth - palette.offsetWidth - 8))}px`
        palette.style.top = `${Math.max(8, Math.min(rect.bottom + 4, innerHeight - palette.offsetHeight - 8))}px`
      }
    }
    const customToggle = event.target.closest('[data-custom-open]')
    if (customToggle && editable()) {
      const form = $('toolbar').querySelector('[data-custom-form]')
      form.hidden = !form.hidden
      customToggle.setAttribute('aria-expanded', String(!form.hidden))
      if (!form.hidden) {
        const current = editor.getAttributes('textColor').color || '#7e22ce'
        form.querySelector('[data-custom-picker]').value = current
        form.querySelector('[data-custom-hex]').value = current
        form.querySelector('[data-custom-error]').textContent = ''
        form.querySelector('[data-custom-hex]').focus()
      }
    }
    if (event.target.closest('[data-custom-apply]') && editable()) applyCustomColor()
    const choice = event.target.closest('[data-color-kind]')
    if (choice && editable()) {
      const mark = choice.dataset.colorKind === 'text' ? 'textColor' : 'highlightColor'
      const chain = editor.chain().focus()
      if (choice.dataset.color) chain.setMark(mark, { color: choice.dataset.color }).run()
      else chain.unsetMark(mark).run()
      choice.closest('[data-palette-content]').hidden = true
      $('toolbar').querySelector(`[data-palette="${choice.dataset.colorKind}"]`).setAttribute('aria-expanded', 'false')
    }
  })
  async function applyCustomColor() {
    const form = $('toolbar').querySelector('[data-custom-form]')
    const hex = form.querySelector('[data-custom-hex]'), error = form.querySelector('[data-custom-error]')
    const value = hex.value.trim().replace(/^(?!#)/, '#').toLowerCase()
    if (!/^#[0-9a-f]{6}$/.test(value)) { error.textContent = 'Enter six hex digits, for example #1a2b3c.'; hex.focus(); return }
    error.textContent = ''
    try {
      const result = await autosave.postJSON(panel.dataset.url, { action: 'custom_color', color: value }, panel)
      state = { ...state, custom_colors: result.custom_colors }
    } catch (err) { error.textContent = err.message; return }
    editor.chain().focus().setMark('textColor', { color: value }).run()
    form.hidden = true
    $('toolbar').querySelector('[data-custom-open]').setAttribute('aria-expanded', 'false')
    $('toolbar').querySelector('[data-palette-content="text"]').hidden = true
    $('toolbar').querySelector('[data-palette="text"]').setAttribute('aria-expanded', 'false')
    renderCustomColors()
  }
  on($('toolbar'), 'input', event => {
    const picker = event.target.closest('[data-custom-picker]'), hex = event.target.closest('[data-custom-hex]')
    const form = $('toolbar').querySelector('[data-custom-form]')
    if (picker) form.querySelector('[data-custom-hex]').value = picker.value
    if (hex && /^#?[0-9a-fA-F]{6}$/.test(hex.value.trim())) form.querySelector('[data-custom-picker]').value = hex.value.trim().replace(/^(?!#)/, '#').toLowerCase()
  })
  on($('toolbar'), 'keydown', event => {
    if (event.key === 'Enter' && event.target.closest('[data-custom-hex]')) { event.preventDefault(); applyCustomColor() }
    if (event.key === 'Escape') {
      for (const palette of $('toolbar').querySelectorAll('[data-palette-content]')) palette.hidden = true
      for (const trigger of $('toolbar').querySelectorAll('[data-palette]')) trigger.setAttribute('aria-expanded', 'false')
      editor.commands.focus()
    }
  })
  on(document, 'pointerdown', event => {
    if (event.target.closest('.script-palette-wrap')) return
    for (const palette of $('toolbar').querySelectorAll('[data-palette-content]')) palette.hidden = true
    for (const trigger of $('toolbar').querySelectorAll('[data-palette]')) trigger.setAttribute('aria-expanded', 'false')
  })
  if (sections) on(sections, 'click', event => {
    const button = event.target.closest('[data-script-section]')
    if (!button || button.disabled || !editable()) return
    // An empty script becomes the section itself, without an empty line above it.
    const where = editor.isEmpty ? { from: 0, to: editor.state.doc.content.size } : editor.state.doc.content.size
    editor.chain()
      .insertContentAt(where, [
        { type: 'heading', attrs: { level: 2 }, content: [{ type: 'text', text: button.dataset.scriptSection }] },
        { type: 'paragraph' },
      ])
      .focus('end')
      .run()
  })
  // "Use as script draft" leaves the page: the concept reaches the server first.
  const toScript = panel.querySelector('.script-to-script')
  if (toScript) on(toScript, 'submit', async event => {
    if (!saver.dirty()) return
    event.preventDefault()
    if (await saver.flush()) toScript.submit()
    else message('Your latest changes are not saved yet. Try again when they are.', 'error')
  })

  // Somebody else's newer version appears here while nobody types in this editor.
  const refresh = setInterval(async () => {
    if (!state || busy || destroyed || document.hidden || saver.dirty()) return
    try {
      const next = await api(selected)
      if (destroyed || saver.dirty()) return
      const latest = next.versions.find(version => version.id === next.latest)
      const changed = (latest?.id || null) !== base || (latest && latest.revision !== revision)
      if (!changed || selected) { state = next; renderMeta(); return }
      if ($('editor').contains(document.activeElement)) {
        notice(`${latest.author} saved ${versionLabel(latest)}. Reload the ${noun} to see it; your next change starts a new version.`)
        state = next
        renderMeta()
        return
      }
      showText(next)
    } catch { /* keep the last known state */ }
  }, 15000)

  function destroy() {
    destroyed = true
    clearInterval(refresh)
    saver.stop()
    for (const [element, type, handler] of listeners) element.removeEventListener(type, handler)
    editor.destroy()
  }

  api().then(next => {
    if (destroyed) return
    showText(next)
  }).catch(error => { $('editor').setAttribute('aria-busy', 'false'); $('message').textContent = ''; message(error.message, 'error') })
  return destroy
}

let mounted = null
function mountPresent() {
  mountCaptions()
  const panel = document.getElementById('script-panel')
  if (!panel || panel.dataset.mounted || !window.jrcAutosave) return
  panel.dataset.mounted = '1'
  mounted = mount(panel)
}
document.addEventListener('jrc:panel-unload', () => {
  if (mounted) { mounted(); mounted = null }
})
document.addEventListener('jrc:panel-ready', mountPresent)
mountPresent()
