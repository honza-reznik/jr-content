const paragraph = { type: 'paragraph' }
const headingText = node => (node?.content || []).map(child => child.text || '').join('')
const heading = (id, title) => ({
  type: 'heading', attrs: { level: 2, outputId: id }, content: [{ type: 'text', text: title }],
})

export function syncOutputSections(document, outputs) {
  const blocks = document.content || []
  const tagged = new Set(blocks.map(block => block.attrs?.outputId).filter(Boolean))
  const legacy = new Map()
  for (const { id, legacyLabel } of outputs) {
    if (legacyLabel && !legacy.has(legacyLabel)) legacy.set(legacyLabel, id)
  }
  const introduction = []
  const sections = new Map()
  let section = introduction
  for (const block of blocks) {
    if (block.type === 'heading') {
      const legacyId = legacy.get(headingText(block))
      const id = block.attrs?.outputId || (legacyId && !tagged.has(legacyId) ? legacyId : null)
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
