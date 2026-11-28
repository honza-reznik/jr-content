import { compareDocs } from './diff.mjs'

export const versionLabel = version => `V${version.number}${version.name ? ` – ${version.name}` : ''}`
export const versionDate = value => new Date(value).toLocaleString('en-GB', { dateStyle: 'medium', timeStyle: 'short' })
const node = (tag, text, className) => {
  const result = document.createElement(tag)
  if (text !== undefined) result.textContent = text
  if (className) result.className = className
  return result
}
const button = text => { const result = node('button', text); result.type = 'button'; return result }

export function syncVersionComments(root, versions) {
  const active = new Set(versions.map(version => version.id))
  for (const row of root.querySelectorAll('[data-comment-text-version]')) {
    if (row.dataset.commentTextVersion) row.hidden = !active.has(row.dataset.commentTextVersion)
  }
}

// All text kinds use this tile, with the same role-aware menu and labels.
export function renderVersions(list, { state, selected, open, act, compare }) {
  list.replaceChildren()
  for (const version of state.versions) {
    const item = node('li', undefined, 'jrc-version-tile')
    const read = button(`${versionLabel(version)}${version.id === state.latest ? ' · Latest' : ''}`)
    read.className = 'jrc-version-read'
    read.append(node('span', `${versionDate(version.saved_at)} · ${version.author}`))
    read.setAttribute('aria-current', String(version.id === (selected || state.latest)))
    read.addEventListener('click', () => open(version.id === state.latest ? null : version.id))
    const trigger = button('⋯')
    trigger.className = 'jrc-version-trigger'
    trigger.setAttribute('aria-label', `Actions for ${versionLabel(version)}`)
    trigger.setAttribute('aria-haspopup', 'menu'); trigger.setAttribute('aria-expanded', 'false')
    const menu = node('div', undefined, 'jrc-version-menu')
    menu.setAttribute('popover', 'auto'); menu.setAttribute('role', 'menu')
    menu.setAttribute('aria-label', `Actions for ${versionLabel(version)}`)
    menu.addEventListener('toggle', () => trigger.setAttribute('aria-expanded', String(menu.matches(':popover-open'))))
    const add = (label, fn, disabled = false) => {
      const choice = button(label); choice.setAttribute('role', 'menuitem'); choice.disabled = disabled; choice.dataset.unavailable = String(disabled)
      choice.addEventListener('click', () => { menu.hidePopover(); trigger.focus(); fn() })
      menu.append(choice)
    }
    const target = { ...version, latestAtMenu: version.id === state.latest }
    if (state.can_edit) {
      add('Rename', async () => {
        const name = await window.jrcUI.prompt(`Name for V${version.number} (optional)`, version.name)
        if (name !== null) act(target, 'rename', { name })
      })
      add('Create new version', () => act(target, 'duplicate'))
      add('Make latest', () => act(target, 'latest'), version.id === state.latest)
    }
    add('Compare', () => compare(target), state.versions.length < 2)
    if (state.can_trash) add('Move to Trash', () => act(target, 'trash'), state.versions.length < 2)
    trigger.addEventListener('click', () => {
      if (menu.matches(':popover-open')) { menu.hidePopover(); return }
      menu.showPopover()
      const rect = trigger.getBoundingClientRect()
      menu.style.left = `${Math.max(8, Math.min(rect.right - 210, innerWidth - 218))}px`
      menu.style.top = `${Math.max(8, Math.min(rect.bottom + 4, innerHeight - menu.offsetHeight - 8))}px`
      menu.querySelector('button:not(:disabled)')?.focus()
    })
    trigger.addEventListener('keydown', event => { if (event.key === 'ArrowDown') { event.preventDefault(); trigger.click() } })
    menu.addEventListener('keydown', event => {
      const choices = [...menu.querySelectorAll('button:not(:disabled)')]
      if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
        event.preventDefault()
        const i = choices.indexOf(document.activeElement)
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? choices.length - 1
          : (i + (event.key === 'ArrowDown' ? 1 : -1) + choices.length) % choices.length
        choices[next]?.focus()
      }
      if (event.key === 'Escape') trigger.focus()
    })
    item.append(read, trigger, menu); list.append(item)
  }
}

const rich = content => content?.type === 'doc' ? content : {
  type: 'doc', content: [{ type: 'paragraph', content: content?.text ? [{ type: 'text', text: content.text }] : [] }],
}
export async function compareVersions(version, state, load) {
  const content = node('div', undefined, 'jrc-version-comparison')
  const controls = node('div', undefined, 'script-compare-controls')
  const select = document.createElement('select')
  const label = node('label', `Compare ${versionLabel(version)} with`)
  for (const other of state.versions.filter(other => other.id !== version.id)) {
    const option = node('option', versionLabel(other)); option.value = other.id; select.append(option)
  }
  label.append(select); controls.append(label)
  const error = node('p', '', 'script-compare-error')
  const diff = node('div', '', 'script-diff')
  diff.setAttribute('aria-live', 'polite')
  content.append(controls, error, node('p', 'Green: added · Red: removed', 'script-version-help'), diff)
  let generation = 0, closed = false
  async function update() {
    const request = ++generation
    diff.textContent = 'Loading comparison…'; window.jrcUI.message(error, '')
    try {
      const snapshot = await load({ old: version.id, new: select.value })
      if (closed || request !== generation) return
      if (snapshot.comparison_error) throw new Error(snapshot.comparison_error)
      const result = compareDocs(rich(snapshot.comparison.old.content), rich(snapshot.comparison.new.content))
      diff.innerHTML = result.html
      diff.setAttribute('aria-label', `Added ${result.stats.added}, removed ${result.stats.removed}, changed ${result.stats.changed} blocks`)
    } catch (err) {
      if (closed || request !== generation) return
      diff.replaceChildren(); window.jrcUI.message(error, err.message, 'error')
    }
  }
  select.addEventListener('change', update)
  const done = window.jrcUI.dialog('Compare versions', content)
  window.jrcUI.refresh(content); update()
  await done; closed = true
}
