export function scriptHeadings(doc) {
  const headings = []
  doc.descendants((node, pos) => {
    if (node.type.name !== 'heading') return
    const level = node.attrs.level
    if (level >= 1 && level <= 3) {
      headings.push({ pos, level, label: node.textContent.trim() || 'Untitled heading' })
    }
  })
  return headings
}

export function formatHeadingInsertion(doc, cursor, output) {
  const heading = {
    type: 'heading',
    attrs: { level: 2, outputId: output.id, outputLabel: output.label },
    content: [{ type: 'text', text: output.label }],
  }
  const emptyParagraph = node => node.type.name === 'paragraph' && !node.content.size
  let position = doc.content.size
  if (!cursor?.depth) {
    if (doc.lastChild && emptyParagraph(doc.lastChild)) {
      position = { from: position - doc.lastChild.nodeSize, to: position }
    }
  } else if (cursor.depth === 1 && emptyParagraph(cursor.parent)) {
    position = { from: cursor.before(1), to: cursor.after(1) }
  } else if (cursor.depth === 1 && cursor.parentOffset === 0) {
    position = cursor.before(1)
  } else if (cursor.depth === 1 && cursor.parent.type.name === 'paragraph' &&
             cursor.parentOffset < cursor.parent.content.size) {
    return { position: cursor.pos, content: [heading] }
  } else {
    position = cursor.after(1)
  }
  return { position, content: [heading, { type: 'paragraph' }] }
}

export function setHeadingLevel(tr, level) {
  const { heading } = tr.doc.type.schema.nodes
  for (const { $from, $to } of tr.selection.ranges) {
    tr.setBlockType($from.pos, $to.pos, heading, node => ({ ...node.attrs, level }))
  }
  return tr.docChanged
}

export function mountScriptOutline(panel, editor, { on, editable, rememberOutput }) {
  const $ = name => panel.querySelector(`#script-${name}`)
  const nav = $('sections'), toggle = $('sections-toggle')
  const links = $('section-links'), empty = $('section-empty')
  const headingToggle = $('heading-toggle'), headingMenu = $('heading-choices')
  const openFormats = $('format-open'), add = $('section-add'), formats = $('format-choices')
  const levelButtons = [...headingMenu.querySelectorAll('[data-heading-level]')]
  const platformIcons = new Map([...panel.querySelectorAll('[data-script-platform]')].map(template =>
    [template.dataset.scriptPlatform, template.content]))
  const narrow = matchMedia('(max-width: 1023px)')
  const key = `jrc:script-contents:${panel.dataset.outlineUser}:${panel.dataset.url}`
  let expanded = false, remembered = false, hasCursor = false
  let headings = [], buttons = [], active = null, choices = [], formatAnchor = null
  let frame = 0

  try {
    const stored = localStorage.getItem(key)
    remembered = stored === 'open' || stored === 'closed'
    expanded = stored === 'open'
  } catch { /* The contents still works when storage is disabled. */ }

  function setExpanded(open) {
    expanded = open
    remembered = true
    try { localStorage.setItem(key, open ? 'open' : 'closed') } catch { /* Keep it for this panel. */ }
    renderVisibility()
  }

  function renderVisibility() {
    if (narrow.matches) {
      nav.setAttribute('popover', 'auto')
      toggle.setAttribute('popovertarget', nav.id)
      nav.hidden = false
      if (expanded && !toggle.hidden) {
        if (!nav.matches(':popover-open')) nav.showPopover({ source: toggle })
        positionMenu(nav, toggle)
      } else {
        nav.hidePopover()
      }
    } else {
      if (nav.matches(':popover-open')) nav.hidePopover()
      nav.removeAttribute('popover')
      toggle.removeAttribute('popovertarget')
      nav.style.removeProperty('left')
      nav.style.removeProperty('top')
      nav.hidden = !expanded
    }
    toggle.setAttribute('aria-expanded', String(expanded))
  }

  function activate(button) {
    if (button === active) return
    active?.removeAttribute('aria-current')
    button?.setAttribute('aria-current', 'location')
    active = button
  }

  function renderHeadings() {
    const next = scriptHeadings(editor.state.doc)
    const layoutSame = next.length === headings.length && next.every(({ label, level }, i) =>
      label === headings[i].label && level === headings[i].level)
    headings = next
    if (!layoutSame) {
      const counts = new Map(), occurrences = new Map()
      for (const { label } of headings) counts.set(label, (counts.get(label) || 0) + 1)
      active = null
      buttons = headings.map(({ label, level }, i) => {
        const number = (occurrences.get(label) || 0) + 1
        occurrences.set(label, number)
        const button = document.createElement('button')
        button.type = 'button'
        button.dataset.headingIndex = i
        button.dataset.level = level
        button.textContent = counts.get(label) > 1 ? `${label} (${number} of ${counts.get(label)})` : label
        return button
      })
      links.replaceChildren(...buttons.map(button => {
        const item = document.createElement('li')
        item.append(button)
        return item
      }))
    }
    empty.hidden = headings.length > 0
    if (!remembered && headings.length) setExpanded(true)
    else if (!layoutSame && nav.matches(':popover-open')) updateViewport()
  }

  function updateSelection() {
    const { $from, from } = editor.state.selection
    const isHeading = $from.parent.type.name === 'heading'
    const attrs = isHeading ? $from.parent.attrs : {}
    headingToggle.dataset.active = String(isHeading)
    for (const button of levelButtons) {
      button.setAttribute('aria-pressed', String(!attrs.outputId && attrs.level === Number(button.dataset.headingLevel)))
    }
    openFormats.setAttribute('aria-pressed', String(Boolean(attrs.outputId)))
    activate(buttons[headings.findLastIndex(({ pos }) => pos < from)])
  }

  function jumpToHeading(index) {
    const heading = headings[index]
    if (!heading) return
    hasCursor = true
    editor.commands.setTextSelection(heading.pos + 1)
    const target = editor.view.nodeDOM(heading.pos)
    if (!target) return
    activate(buttons[index])
    target.focus({ preventScroll: true })
    target.scrollIntoView({ block: 'start' })
  }

  function jumpToFormatLink() {
    const id = location.hash.slice(1)
    if (!id.startsWith('script-output-')) return
    const target = document.getElementById(id)
    if (panel.contains(target)) jumpToHeading(headings.findIndex(({ pos }) => editor.view.nodeDOM(pos) === target))
  }

  function positionMenu(menu, anchor) {
    const rect = anchor.getBoundingClientRect()
    const left = Math.min(rect.left, innerWidth - menu.offsetWidth - 8)
    const below = rect.bottom + 4
    const above = rect.top - menu.offsetHeight - 4
    const bottomLimit = innerHeight - menu.offsetHeight - 8
    menu.style.left = `${Math.max(8, left)}px`
    menu.style.top = `${Math.max(8, below > bottomLimit && above >= 8 ? above : Math.min(below, bottomLimit))}px`
  }

  function showMenu(menu, anchor) {
    menu.showPopover({ source: anchor })
    positionMenu(menu, anchor)
    menu.querySelector('button:not(:disabled)')?.focus({ preventScroll: true })
  }

  function showFormats(anchor) {
    if (!editable() || !choices.length) return
    if (formats.matches(':popover-open') && anchor === formatAnchor) {
      formats.hidePopover()
      return
    }
    headingMenu.hidePopover()
    formatAnchor = anchor
    formats.replaceChildren(...choices.map(({ id, label, platform, icon_url: iconUrl }) => {
      const button = document.createElement('button')
      button.type = 'button'
      button.dataset.insertOutput = id
      const icon = document.createElement('span')
      icon.setAttribute('aria-hidden', 'true')
      icon.className = 'script-format-icon'
      if (iconUrl) {
        const image = document.createElement('img')
        image.src = iconUrl
        image.alt = ''
        icon.append(image)
      } else {
        const template = platformIcons.get(platform) || platformIcons.get('custom')
        if (template) icon.append(template.cloneNode(true))
      }
      const name = document.createElement('span')
      name.textContent = label
      button.append(icon, name)
      return button
    }))
    showMenu(formats, anchor)
  }

  on(toggle, 'click', event => {
    event.preventDefault()
    formats.hidePopover()
    setExpanded(!expanded)
  })
  on(nav, 'beforetoggle', event => {
    if (!narrow.matches || event.newState !== 'closed') return
    // A mobile dismissal only closes this instance. The Contents button saves the preference.
    expanded = false
    toggle.setAttribute('aria-expanded', 'false')
  })
  on(links, 'click', event => {
    const button = event.target.closest('[data-heading-index]')
    if (!button) return
    if (narrow.matches) nav.hidePopover()
    jumpToHeading(Number(button.dataset.headingIndex))
  })
  on(headingToggle, 'click', () => {
    if (!editable()) return
    if (headingMenu.matches(':popover-open')) headingMenu.hidePopover()
    else showMenu(headingMenu, headingToggle)
  })
  on(headingMenu, 'click', event => {
    const level = event.target.closest('[data-heading-level]')?.dataset.headingLevel
    if (!level || !editable()) return
    headingMenu.hidePopover()
    editor.chain().focus().command(({ tr }) => setHeadingLevel(tr, Number(level))).run()
  })
  on(openFormats, 'click', () => showFormats(headingToggle))
  on(add, 'click', () => showFormats(add))
  on(formats, 'click', event => {
    const id = event.target.closest('[data-insert-output]')?.dataset.insertOutput
    const output = choices.find(item => item.id === id)
    if (!output || !editable()) return
    const { doc, selection } = editor.state
    const { position, content } = formatHeadingInsertion(doc, hasCursor ? selection.$head : null, output)
    formats.hidePopover()
    rememberOutput(output.id)
    editor.chain().insertContentAt(position, content).focus().run()
  })
  on(headingMenu, 'toggle', () => {
    headingToggle.setAttribute('aria-expanded', String(headingMenu.matches(':popover-open')))
  })
  on(formats, 'toggle', () => {
    const open = formats.matches(':popover-open')
    add.setAttribute('aria-expanded', String(open && formatAnchor === add))
    openFormats.setAttribute('aria-expanded', String(open && formatAnchor === headingToggle))
  })
  for (const menu of [headingMenu, formats]) {
    on(menu, 'keydown', event => {
      if (event.key !== 'Escape') return
      event.preventDefault()
      menu.hidePopover()
      const anchor = menu === headingMenu ? headingToggle : formatAnchor
      anchor?.focus({ preventScroll: true })
    })
  }
  on(window, 'hashchange', jumpToFormatLink)
  const scrollContainer = panel.closest('[data-jrc-app-main] > div') || panel.closest('[data-jrc-app-main]')
  const updateViewport = () => {
    if (frame) return
    frame = requestAnimationFrame(() => {
      frame = 0
      if (!panel.isConnected) return
      if (nav.matches(':popover-open')) positionMenu(nav, toggle)
      if (headingMenu.matches(':popover-open')) positionMenu(headingMenu, headingToggle)
      if (formats.matches(':popover-open')) positionMenu(formats, formatAnchor)
      if (!expanded || editor.view.dom.contains(document.activeElement) || !headings.length) return
      const top = Math.max(0, scrollContainer?.getBoundingClientRect().top || 0)
      // When reading, keep the heading nearest the top of the visible document selected.
      const index = headings.findLastIndex(({ pos }) => editor.view.nodeDOM(pos)?.getBoundingClientRect().top <= top + 64)
      activate(buttons[Math.max(0, index)])
    })
  }
  if (scrollContainer) on(scrollContainer, 'scroll', updateViewport)
  on(narrow, 'change', renderVisibility)
  on(window, 'resize', updateViewport)
  renderVisibility()
  return {
    transaction(transaction) {
      if (transaction.docChanged) renderHeadings()
      if (transaction.docChanged || transaction.selectionSet) updateSelection()
    },
    focus() { hasCursor = true },
    resetCursor() { hasCursor = false },
    isMenuOpen() { return headingMenu.matches(':popover-open') || formats.matches(':popover-open') },
    render(state) {
      toggle.hidden = !state
      const available = editable()
      const next = available ? state.output_choices : []
      if (!available || JSON.stringify(choices) !== JSON.stringify(next)) formats.hidePopover()
      choices = next
      add.hidden = !available
      add.disabled = !choices.length
      openFormats.disabled = !choices.length
      add.title = openFormats.title = choices.length || !available ? '' : 'Add a format to this post first'
      if (!available) headingMenu.hidePopover()
      renderVisibility()
    },
    jumpToFormatLink,
    destroy() { cancelAnimationFrame(frame) },
  }
}
