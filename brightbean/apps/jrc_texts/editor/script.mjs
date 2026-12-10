import { Editor } from '@tiptap/core'
import { Placeholder } from '@tiptap/extensions'
import { editorExtensions } from './extensions.mjs'
import { renderVersions as versionTiles, compareVersions, syncVersionComments, versionLabel, versionDate as date } from './version-controls.mjs'
import { mountCaptions } from './captions.mjs'
import { ScriptOutputHeadings, filterPastedOutputs, outputHeadings } from './output-sections.mjs'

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
  const toolbar = $('toolbar')
  const autosave = window.jrcAutosave
  const device = autosave.deviceId()
  let state = null, selected = null, comparisonChoice = null, busy = false, destroyed = false
  let textLoad = 0, applyingColor = false
  // The saved version this editor writes on top of (null before the first one) and its revision.
  let base = null, revision = 0, initialRead = true

  const editable = () => !!state?.can_edit && !selected && !busy && !destroyed
  const sections = $('sections')
  const sectionMenu = $('sections-menu'), sectionToggle = $('sections-toggle')
  const sectionLinks = $('section-links'), sectionAdd = $('section-add'), sectionChoices = $('section-choices')
  let choosingOutput = false, renderedLinks = '', renderedChoices = '', loadedOutputChoices = ''
  let knownOutputs = new Set()
  // Created before the editor: TipTap may report its first transaction while being constructed.
  const saver = autosave.create({
    root: panel,
    status: $('status'),
    async send() {
      const result = await autosave.postJSON(panel.dataset.url, {
        action: 'autosave', base, revision, device,
        content: editor.getJSON(),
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
    extensions: [...editorExtensions(), ...(sections ? [ScriptOutputHeadings] : []), Placeholder.configure({ placeholder: panel.dataset.empty || `Write the ${noun}…` })],
    content: empty,
    editable: false,
    editorProps: {
      attributes: { role: 'textbox', 'aria-label': `${Noun} text`, 'aria-multiline': 'true' },
      transformPasted: slice => {
        const available = (state?.output_choices || []).map(output => output.id)
        return filterPastedOutputs(slice, new Set([...knownOutputs, ...available]))
      },
    },
    onUpdate() { if (editable()) saver.changed() },
    onTransaction({ editor: current, transaction }) {
      for (const button of toolbar.querySelectorAll('[data-command]')) {
        const command = button.dataset.command
        if (command === 'undo' || command === 'redo') continue
        button.setAttribute('aria-pressed', String(command === 'h2'
          ? current.isActive('heading', { level: 2 }) : current.isActive(command)))
      }
      for (const [type, mark] of [['text', 'textColor'], ['highlight', 'highlightColor']]) {
        const trigger = toolbar.querySelector(`[data-palette="${type}"]`)
        const color = current.getAttributes(mark).color
        if (trigger) trigger.style.setProperty('--chosen-color', color || (type === 'text' ? '#292524' : 'transparent'))
        for (const choice of toolbar.querySelectorAll(`[data-color-kind="${type}"]`)) {
          choice.setAttribute('aria-pressed', String(color === choice.dataset.color || (!color && !choice.dataset.color)))
        }
      }
      if (transaction.docChanged) renderSections(current)
    },
  })

  function renderSections(current) {
    if (!sections) return
    const headings = outputHeadings(current.state.doc).map(({ node, pos }) => ({
      pos, label: node.textContent.trim() || 'Untitled heading',
    }))
    const choices = editable() ? state.output_choices : []
    const linksJSON = JSON.stringify(headings), choicesJSON = JSON.stringify(choices)
    if (renderedLinks !== linksJSON) {
      renderedLinks = linksJSON
      const counts = new Map(), occurrences = new Map()
      for (const { label } of headings) counts.set(label, (counts.get(label) || 0) + 1)
      sectionLinks.replaceChildren(...headings.map(({ pos, label }) => {
        const number = (occurrences.get(label) || 0) + 1
        occurrences.set(label, number)
        const title = counts.get(label) > 1 ? `${label} (${number} of ${counts.get(label)})` : label
        return sectionButton(title, 'headingPosition', pos)
      }))
    }
    if (renderedChoices !== choicesJSON) {
      renderedChoices = choicesJSON
      sectionChoices.replaceChildren(...choices.map(({ id, label }) => sectionButton(label, 'insertOutput', id)))
    }
    sectionAdd.hidden = !headings.length || !choices.length
    sectionAdd.setAttribute('aria-expanded', String(choosingOutput))
    sectionChoices.hidden = !choices.length || (!choosingOutput && !!headings.length)
    sections.hidden = !headings.length && !choices.length
  }

  function sectionButton(label, key, value) {
    const button = document.createElement('button')
    button.type = 'button'
    button.dataset[key] = value
    button.textContent = label
    return button
  }

  function openSectionMenu(open) {
    if (!open) choosingOutput = false
    sectionMenu.hidden = !open
    sectionToggle.setAttribute('aria-expanded', String(open))
    renderSections(editor)
  }

  function jumpToHeading(target) {
    if (!target) return
    target.focus({ preventScroll: true })
    target.scrollIntoView({ block: 'start' })
  }

  function jumpToFormatLink() {
    const id = location.hash.slice(1)
    if (id.startsWith('script-output-')) {
      const target = document.getElementById(id)
      if (panel.contains(target)) jumpToHeading(target)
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

  // P2-B50/P2-B64: independent custom text and highlight colors shared within the workspace.
  function renderCustomColors() {
    const canEdit = editable()
    for (const slots of toolbar.querySelectorAll('[data-custom-slots]')) {
      const kind = slots.dataset.colorKind
      const colors = state?.[kind === 'highlight' ? 'custom_highlight_colors' : 'custom_colors'] || []
      const mark = kind === 'highlight' ? 'highlightColor' : 'textColor'
      const currentColor = editor.getAttributes(mark).color
      for (const button of slots.children) {
        const number = Number(button.dataset.customSlot)
        const color = colors[number - 1]
        button.disabled = !color || !canEdit
        button.classList.toggle('script-swatch-empty', !color)
        if (color) {
          Object.assign(button.dataset, { colorKind: kind, color })
          button.setAttribute('aria-label', `Custom ${kind} color ${number}: ${color}`)
          button.style.setProperty('--swatch', color)
          button.setAttribute('aria-pressed', String(currentColor === color))
        } else {
          delete button.dataset.colorKind
          delete button.dataset.color
          button.setAttribute('aria-label', `Custom ${kind} color slot ${number}, empty`)
          button.style.removeProperty('--swatch')
          button.removeAttribute('aria-pressed')
        }
      }
    }
  }

  function closePalettes() {
    for (const palette of toolbar.querySelectorAll('[data-palette-content]')) palette.hidden = true
    for (const trigger of toolbar.querySelectorAll('[data-palette]')) trigger.setAttribute('aria-expanded', 'false')
  }

  function positionPalette(palette) {
    const trigger = toolbar.querySelector(`[data-palette="${palette.dataset.paletteContent}"]`)
    const rect = trigger.getBoundingClientRect()
    const height = palette.offsetHeight
    const bottomLimit = innerHeight - height - 8
    const below = rect.bottom + 4
    const above = rect.top - height - 4
    palette.style.left = `${Math.max(8, Math.min(rect.left, innerWidth - palette.offsetWidth - 8))}px`
    const top = below > bottomLimit && above >= 8 && above <= bottomLimit ? above : Math.min(below, bottomLimit)
    palette.style.top = `${Math.max(8, top)}px`
  }

  function controls() {
    if (destroyed) return
    const on = editable()
    if (editor.isEditable !== on) editor.setEditable(on, false)
    const readOnly = String(!on)
    if (toolbar.dataset.readOnly !== readOnly) {
      closePalettes()
      toolbar.dataset.readOnly = readOnly
      toolbar.setAttribute('aria-label', on ? 'Text formatting' : 'Workspace colors')
      toolbar.querySelector('[data-palette="text"]').setAttribute('aria-label', on ? 'Text color' : 'Custom colors')
    }
    toolbar.hidden = !state || busy
    renderCustomColors()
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
    textLoad += 1
    state = next
    const latest = state.versions.find(version => version.id === state.latest)
    base = latest ? latest.id : null
    revision = latest ? latest.revision : 0
    const content = state.shown?.content || empty
    if (sections) {
      loadedOutputChoices = JSON.stringify(state.output_choices)
      knownOutputs = new Set(state.output_choices.map(output => output.id))
      for (const block of content.content || []) {
        if (block.attrs?.outputId) knownOutputs.add(block.attrs.outputId)
      }
    }
    editor.chain().setMeta('addToHistory', false).setContent(content, { emitUpdate: false }).run()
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
  on(toolbar, 'mousedown', event => {
    if (editable() && event.target.closest('button')) event.preventDefault()
  })
  on(toolbar, 'click', event => {
    const button = event.target.closest('[data-command]')
    if (button && editable()) commands[button.dataset.command](editor.chain().focus()).run()
    const trigger = event.target.closest('[data-palette]')
    if (trigger && (trigger.dataset.palette === 'text' || editable())) {
      const palette = toolbar.querySelector(`[data-palette-content="${trigger.dataset.palette}"]`)
      const opening = palette.hidden
      closePalettes()
      if (opening) {
        palette.hidden = false
        trigger.setAttribute('aria-expanded', 'true')
        positionPalette(palette)
      }
    }
    const customToggle = event.target.closest('[data-custom-open]')
    if (customToggle && editable()) {
      const customForm = customToggle.parentElement.querySelector('[data-custom-form]')
      const mark = customForm.dataset.colorKind === 'highlight' ? 'highlightColor' : 'textColor'
      customForm.hidden = !customForm.hidden
      customToggle.setAttribute('aria-expanded', String(!customForm.hidden))
      if (!customForm.hidden) {
        const current = editor.getAttributes(mark).color || '#7e22ce'
        customForm.querySelector('[data-custom-picker]').value = current
        customForm.querySelector('[data-custom-hex]').value = current
        customForm.querySelector('[data-custom-error]').textContent = ''
      }
      positionPalette(customForm.closest('[data-palette-content]'))
      if (!customForm.hidden) customForm.querySelector('[data-custom-hex]').focus({ preventScroll: true })
    }
    const apply = event.target.closest('[data-custom-apply]')
    if (apply) applyCustomColor(apply.closest('[data-custom-form]'))
    const choice = event.target.closest('[data-color-kind]')
    if (choice && editable()) {
      const mark = choice.dataset.colorKind === 'text' ? 'textColor' : 'highlightColor'
      const chain = editor.chain().focus()
      if (choice.dataset.color) chain.setMark(mark, { color: choice.dataset.color }).run()
      else chain.unsetMark(mark).run()
      closePalettes()
    }
  })
  async function applyCustomColor(customForm) {
    if (!editable() || applyingColor) return
    const kind = customForm.dataset.colorKind
    const mark = kind === 'highlight' ? 'highlightColor' : 'textColor'
    const customApply = customForm.querySelector('[data-custom-apply]')
    const palette = customForm.closest('[data-palette-content]')
    const hex = customForm.querySelector('[data-custom-hex]'), error = customForm.querySelector('[data-custom-error]')
    const value = hex.value.trim().replace(/^(?!#)/, '#').toLowerCase()
    if (!/^#[0-9a-f]{6}$/.test(value)) {
      error.textContent = 'Enter six hex digits, for example #1a2b3c.'
      positionPalette(palette)
      hex.focus()
      return
    }
    const load = textLoad
    const { doc, selection } = editor.state
    error.textContent = ''
    applyingColor = true
    customApply.setAttribute('aria-disabled', 'true')
    try {
      const result = await autosave.postJSON(panel.dataset.url, { action: 'custom_color', kind, color: value }, panel)
      if (destroyed) return
      state = { ...state, ...(kind === 'highlight'
        ? { custom_highlight_colors: result.custom_highlight_colors }
        : { custom_colors: result.custom_colors }) }
      renderCustomColors()
    } catch (err) {
      if (editable() && textLoad === load && !palette.hidden) {
        error.textContent = err.message
        positionPalette(palette)
      }
      return
    } finally {
      applyingColor = false
      customApply.removeAttribute('aria-disabled')
    }

    if (!editable() || textLoad !== load) return
    const returnFocus = palette.contains(document.activeElement)
    customForm.hidden = true
    customForm.parentElement.querySelector('[data-custom-open]').setAttribute('aria-expanded', 'false')
    if (!palette.hidden) closePalettes()

    const currentSelection = editor.state.selection
    const sameSelection = currentSelection.eq(selection)
    // Positions are safe only in the captured document. Keep a newer selection where the user left it.
    if (editor.state.doc === doc && (!selection.empty || sameSelection)) {
      const chain = editor.chain()
      if (!sameSelection) chain.command(({ tr }) => { tr.setSelection(selection); return true })
      chain.setMark(mark, { color: value })
      if (!sameSelection) {
        chain.command(({ tr }) => { tr.setSelection(currentSelection.getBookmark().resolve(tr.doc)); return true })
      }
      chain.run()
      if (returnFocus) editor.commands.focus()
    } else if (returnFocus) {
      toolbar.querySelector(`[data-palette="${kind}"]`).focus()
    }
  }
  on(toolbar, 'input', event => {
    const picker = event.target.closest('[data-custom-picker]'), hex = event.target.closest('[data-custom-hex]')
    const form = event.target.closest('[data-custom-form]')
    if (picker) form.querySelector('[data-custom-hex]').value = picker.value
    if (hex && /^#?[0-9a-fA-F]{6}$/.test(hex.value.trim())) form.querySelector('[data-custom-picker]').value = hex.value.trim().replace(/^(?!#)/, '#').toLowerCase()
  })
  on(toolbar, 'keydown', event => {
    if (event.key === 'Enter' && event.target.closest('[data-custom-hex]')) { event.preventDefault(); applyCustomColor(event.target.closest('[data-custom-form]')) }
    const trigger = toolbar.querySelector('[data-palette][aria-expanded="true"]')
    if (event.key === 'Escape' && trigger) {
      closePalettes()
      trigger.focus()
    }
  })
  on(document, 'pointerdown', event => {
    if (!event.target.closest('.script-palette-wrap')) closePalettes()
  })
  on(window, 'resize', () => {
    const palette = toolbar.querySelector('[data-palette-content]:not([hidden])')
    if (palette) positionPalette(palette)
  })
  if (sections) {
    on(sections, 'mousedown', event => {
      if (editable() && event.target.closest('button')) event.preventDefault()
    })
    on(sections, 'click', event => {
      if (event.target === sectionToggle) openSectionMenu(sectionMenu.hidden)
      if (event.target === sectionAdd) {
        choosingOutput = !choosingOutput
        renderSections(editor)
      }
      const link = event.target.closest('[data-heading-position]')
      if (link) {
        openSectionMenu(false)
        jumpToHeading(editor.view.nodeDOM(Number(link.dataset.headingPosition)))
      }
      const choice = event.target.closest('[data-insert-output]')
      if (choice && editable()) {
        const output = state.output_choices.find(item => item.id === choice.dataset.insertOutput)
        if (!output) return
        const { $from } = editor.state.selection
        const start = $from.depth ? $from.before(1) : $from.pos
        const end = $from.depth ? $from.after(1) : $from.pos
        const emptyParagraph = $from.depth === 1 && $from.parent.type.name === 'paragraph' && !$from.parent.content.size
        const position = emptyParagraph ? { from: start, to: end }
          : $from.depth === 1 && $from.parentOffset === 0 ? start : end
        knownOutputs.add(output.id)
        editor.chain().insertContentAt(position, [
          { type: 'heading', attrs: { level: 2, outputId: output.id, outputLabel: output.label },
            content: [{ type: 'text', text: output.label }] },
          { type: 'paragraph' },
        ]).focus().run()
        openSectionMenu(false)
      }
    })
    on(sections, 'keydown', event => {
      if (event.key === 'Escape' && !sectionMenu.hidden) {
        openSectionMenu(false)
        sectionToggle.focus()
      }
    })
    on(window, 'hashchange', jumpToFormatLink)
  }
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
      const outputsChanged = sections && loadedOutputChoices !== JSON.stringify(next.output_choices)
      if ((!changed && !outputsChanged) || selected) { state = next; renderMeta(); return }
      if ($('editor').contains(document.activeElement)) {
        if (changed && latest) {
          notice(`${latest.author} saved ${versionLabel(latest)}. Reload the ${noun} to see it; your next change starts a new version.`)
        }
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
    if (sections) jumpToFormatLink()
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
