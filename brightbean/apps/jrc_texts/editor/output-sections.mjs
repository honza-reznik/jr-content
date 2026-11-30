const paragraph = { type: 'paragraph' }
const headingText = node => (node?.content || []).map(child => child.text || '').join('')
const heading = (id, title) => ({
  type: 'heading', attrs: { level: 2, outputId: id }, content: [{ type: 'text', text: title }],
})

export function syncOutputSections(document, outputs) {
  const blocks = document.content || []
  const tagged = new Set(blocks.map(block => block.attrs?.outputId).filter(Boolean))
  const titles = new Map()
  for (const { id, label, legacyLabel } of outputs) {
    if (tagged.has(id)) continue
    for (const title of new Set([label, legacyLabel].filter(Boolean))) {
      titles.set(title, [...(titles.get(title) || []), id])
    }
  }
  const introduction = []
  const sections = new Map()
  let section = introduction
  for (const block of blocks) {
    if (block.type === 'heading') {
      const title = headingText(block).trim()
      const sameTitle = block.attrs?.level === 2 ? titles.get(title) : undefined
      const id = block.attrs?.outputId || (sameTitle?.length === 1 ? sameTitle[0] : null)
      if (id && !sections.has(id)) {
        section = [block]
        sections.set(id, section)
        continue
      }
    }
    section.push(block)
  }
  const current = []
  for (const { id, label } of outputs) {
    const [, ...body] = sections.get(id) || []
    current.push(heading(id, label), ...(body.length ? body : [paragraph]))
    sections.delete(id)
  }
  for (const [id, [original, ...body]] of sections) {
    const label = headingText(original).replace(/ \((in Trash|removed)\)$/, '')
    current.push(heading(id, `${label} (removed)`), ...body)
  }
  const emptyIntro = introduction.length === 1 && introduction[0].type === 'paragraph'
    && !introduction[0].content?.length
  const content = [...(emptyIntro && current.length ? [] : introduction), ...current]
  return { ...document, content: content.length ? content : [paragraph] }
}

// Compare the actual transaction mapping, not just the set of IDs: a cut/paste
// of a boundary must not be mistaken for an edit of one section's body.
export function preservesOutputBoundaries(tr, state) {
  const boundaries = doc => {
    const result = []
    doc.forEach((node, pos) => {
      if (node.type.name === 'heading' && node.attrs.outputId) result.push({ node, pos })
    })
    return result
  }
  const before = boundaries(state.doc), after = boundaries(tr.doc)
  if (before.length !== after.length) return false
  return before.every(({ node, pos }, index) => {
    const start = tr.mapping.mapResult(pos, 1)
    const end = tr.mapping.mapResult(pos + node.nodeSize, -1)
    return !start.deleted && !end.deleted && after[index].pos === start.pos
      && end.pos === start.pos + node.nodeSize && node.eq(after[index].node)
  })
}
